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
