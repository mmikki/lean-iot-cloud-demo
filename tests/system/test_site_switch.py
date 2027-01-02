"""From one by one to a store, and back (docs/site.md, section 5.6): the cloud's side, with a gateway in Python."""

import os
import time

import dcbor
import recon
import test_sites
from conftest import until

recon.schema("readings", 1, {"topics": (dict, False), "live_until": (int, False)})
site, released, readings = test_sites.site, test_sites.released, test_sites.readings
STORE = {"waiting": 0, "oldest_s": 0, "delay_ms": None, "used_pct": 0, "dropped": {"full": 0, "expired": 0, "too_large": 0},
         "set_aside": 0}


def rules(g):
    return {r["name"] for r in g.content("fwd")["rules"]}


def topics(g):
    return set((g.content("readings") or {}).get("topics", {}))


def says(g, name, uses=True):
    content = g.core.flash["domains"]["readings"]["content"]
    g.state(store=STORE | {"store": name}, readings=recon.h(content) if uses and content != recon.EMPTY else None)


def the_site(cloud, g):
    return next(s for s in cloud.operator("GET", "/sites?limit=200")[1] if s["gateway"] == g.serial)


def with_a_store(cloud, site):
    s = site(more=("readings",))
    g, name = s.gateway, os.urandom(8)
    says(g, name)
    until(lambda: topics(g) == {"+/telemetry", "+/event"})
    return s, g, name


def test_the_old_way_ends_only_when_the_store_takes_the_readings(cloud, site):
    s = site(more=("readings",))
    g, name = s.gateway, os.urandom(8)
    time.sleep(2)
    assert {"telemetry", "event", "batch"} <= rules(g) and topics(g) == set()       # no store: nothing changes
    assert the_site(cloud, g)["by_store"] is False
    says(g, name)
    until(lambda: topics(g) == {"+/telemetry", "+/event"})
    says(g, name, uses=False)                   # it has the settings now, and doesn't use them yet
    time.sleep(2)
    assert "telemetry" in rules(g)
    says(g, name)
    until(lambda: not {"telemetry", "event"} & rules(g) and "batch" in rules(g))
    until(lambda: the_site(cloud, g)["by_store"] is True)
    assert not cloud.alarms(g.serial)


def test_back_to_one_by_one_and_to_the_store_again(cloud, site):
    """First the forwarder takes them again, and then the store leaves them: a few may count twice, and none is missing."""
    s, g, name = with_a_store(cloud, site)
    says(g, name)
    until(lambda: "telemetry" not in rules(g))

    def asks(who, batches):
        return who("PUT", f"/sites/{s.name}/readings", {"by_store": batches, "reason": "a test"})
    assert asks(cloud.releaser, False)[0] == 403
    assert cloud.operator("PUT", "/sites/no-such/readings", {"by_store": False, "reason": "a test"})[0] == 404
    assert cloud.operator.ask("PUT", f"/sites/{s.name}/readings", {"by_store": False, "reason": "a test"}) == ("done", None)
    until(lambda: {"telemetry", "event", "batch"} <= rules(g))      # what still waits in the store may come
    until(lambda: not {"+/telemetry", "+/event"} & topics(g))
    says(g, name)
    time.sleep(2)
    assert "telemetry" in rules(g) and the_site(cloud, g)["by_store"] is False
    assert cloud.operator.ask("PUT", f"/sites/{s.name}/readings", {"by_store": True, "reason": "a test"}) == ("done", None)
    until(lambda: topics(g) == {"+/telemetry", "+/event"})
    assert "telemetry" in rules(g)
    says(g, name)
    until(lambda: "telemetry" not in rules(g))
    assert [a["detail"]["by_store"] for a in cloud.operator("GET", f"/audit?serial={g.serial}&limit=200")[1]
            if a["action"] == "readings_done"] == [True, False]


def test_an_operators_own_rules_stay(cloud, site):
    s, g, name = with_a_store(cloud, site)
    mine = {"rules": [r for r in g.content("fwd")["rules"] if r["name"] != "check"]}
    assert cloud.configure(g.serial, mine, "fwd") == ("done", None)
    until(lambda: "check" not in rules(g))
    says(g, name)
    time.sleep(2)
    assert g.content("fwd") == mine


def test_a_store_that_is_gone_is_an_alarm(cloud, site):
    s, g, name = with_a_store(cloud, site)
    says(g, name)
    until(lambda: "telemetry" not in rules(g))
    g.state()                                   # its program runs, and the store doesn't
    time.sleep(2)
    assert "no_store" not in cloud.alarms(g.serial)         # it may just be starting
    test_sites.earlier(cloud, g, 2)
    until(lambda: "no_store" in cloud.alarms(g.serial), timeout=20)
    assert "telemetry" not in rules(g)          # a person decides
    says(g, name)
    until(lambda: cloud.alarms(g.serial)["no_store"]["detail"].startswith("Over, "))


def test_a_reading_on_its_way_when_its_device_is_held_is_no_alarm(cloud, site):
    """The list takes a second. What a healthy device sends until then is kept apart, and nobody is called for it."""
    s = site()
    g, b = s.gateway, released(cloud, s.boards[0])
    assert cloud.change(b.serial, "hold") == ("done", None)
    now = int(time.time() * 1000)
    g.publish("fwd/site/batch", dcbor.encode({"v": 1, "store": os.urandom(8), "id": 1,
                                              "readings": [[1, f"{b.serial}/telemetry", now, b'{"temp_mc": 1}']]}), 1)
    assert "refused" not in dcbor.decode(g.batch_answers.get(timeout=10))
    assert cloud.one("SELECT apart FROM telemetry.site_reading WHERE gateway = %s", g.serial) == "held"
    assert readings(cloud, b.serial) == 0 and "readings_apart" not in cloud.alarms(g.serial)


def test_an_old_word_of_the_store_doesnt_count(cloud, site):
    """Back, and to the store again at once: its last word is from before, and it isn't taking anything now."""
    s, g, name = with_a_store(cloud, site)
    says(g, name)
    until(lambda: "telemetry" not in rules(g))

    def by_store(yes):
        assert cloud.operator.ask("PUT", f"/sites/{s.name}/readings", {"by_store": yes, "reason": "a test"}) == ("done", None)
    by_store(False)
    until(lambda: "telemetry" in rules(g) and topics(g) == {f"{g.serial}/telemetry"})
    by_store(True)
    until(lambda: topics(g) == {"+/telemetry", "+/event"})
    time.sleep(3)
    assert "telemetry" in rules(g)
    says(g, name)
    until(lambda: "telemetry" not in rules(g))


# --- The view within a second: live ------------------------------------------------------------

def live(cloud, s, minutes, who=None):
    return (who or cloud.operator).ask("PUT", f"/sites/{s.name}/live", {"minutes": minutes})


def taken_over(cloud, site):
    s, g, name = with_a_store(cloud, site)
    says(g, name)
    until(lambda: "telemetry" not in rules(g))
    return s, g, name


def test_a_site_is_live_for_a_while_and_then_no_more(cloud, site):
    s, g, name = taken_over(cloud, site)
    normal = g.content("readings")
    assert "live_until" not in normal and the_site(cloud, g)["live_until"] is None
    assert normal["topics"]["+/telemetry"]["live_ms"] < 1000 < normal["topics"]["+/telemetry"]["wait_ms"]
    assert live(cloud, s, 15) == ("done", None)
    content = until(lambda: "live_until" in (c := g.content("readings")) and c)
    assert content["topics"] == normal["topics"] and abs(content["live_until"] - time.time() - 900) < 5
    seen = the_site(cloud, g)
    assert seen["live_until"] and seen["live"] is False         # the store hasn't said that it knows
    says(g, name)
    until(lambda: the_site(cloud, g)["live"] is True)
    assert the_site(cloud, g)["by_store"] is True and not {"telemetry", "event"} & rules(g)
    b = cloud.operator("GET", f"/devices/{s.boards[0].serial}")[1]
    assert b["live_until"] == seen["live_until"] and b["live"] is True
    # Again is longer, and 0 is the end.
    assert live(cloud, s, 60) == ("done", None)
    until(lambda: g.content("readings")["live_until"] > time.time() + 3500)
    assert live(cloud, s, 0) == ("done", None)
    until(lambda: g.content("readings") == normal)
    until(lambda: the_site(cloud, g)["live_until"] is None)
    assert [a["detail"]["minutes"] for a in cloud.operator("GET", f"/audit?serial={g.serial}&limit=200")[1]
            if a["action"] == "live_done"] == [0, 60, 15]


def test_live_ends_by_itself_and_the_gateway_neednt_be_told(cloud, site):
    s, g, name = taken_over(cloud, site)
    assert live(cloud, s, 1) == ("done", None)
    content = until(lambda: "live_until" in (c := g.content("readings")) and c)
    cloud.db.execute("UPDATE platform.site SET live_until = live_until - interval '2 minutes' WHERE name = %s", (s.name,))
    until(lambda: g.content("readings")["live_until"] == content["live_until"] - 120)
    assert (x := the_site(cloud, g))["live_until"] is None and x["live"] is False
    changes = cloud.one("SELECT last_n FROM platform.config_domain WHERE serial = %s AND domain = 'readings'", g.serial)
    assert live(cloud, s, 0) == ("done", None)          # it is over already: nothing to send
    time.sleep(2)
    assert changes == cloud.one("SELECT last_n FROM platform.config_domain WHERE serial = %s AND domain = 'readings'", g.serial)


def test_who_may_ask_for_live_and_for_what(cloud, site):
    s = site(more=("readings",))
    assert cloud.releaser("PUT", f"/sites/{s.name}/live", {"minutes": 15})[0] == 403
    assert cloud.operator("PUT", "/sites/no-such/live", {"minutes": 15})[0] == 404
    for wrong in (-1, 61, "x", None):
        assert cloud.operator("PUT", f"/sites/{s.name}/live", {"minutes": wrong})[0] == 422
    state, why = live(cloud, s, 15)                     # one by one: each comes at once
    assert state == "failed" and "one by one" in why


def test_live_counts_as_a_change_of_the_gateway(cloud, site):
    """Each wears its flash, and it drops those that are too many."""
    s, g, name = taken_over(cloud, site)
    got = [cloud.operator("PUT", f"/sites/{s.name}/live", {"minutes": 1 + n})[0] for n in range(17)]
    assert got[:15] == [202] * 15 and got[15:] == [429, 429]


def test_settings_that_an_operator_wrote_stay(cloud, site):
    s, g, name = taken_over(cloud, site)
    mine = {"topics": {"+/telemetry": {"wait_ms": 1234}, "+/event": {"wait_ms": 250}}}
    assert cloud.configure(g.serial, mine, "readings") == ("done", None)
    until(lambda: g.content("readings") == mine)
    state, why = live(cloud, s, 15)
    assert state == "failed" and "by hand" in why
    time.sleep(2)
    assert g.content("readings") == mine
