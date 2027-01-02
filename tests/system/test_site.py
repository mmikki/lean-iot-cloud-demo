"""The site of the demo, with its real programs: the client's firmware on boards that have no other way than the site's broker,
its forwarder, and the site's program (docs/site.md). The cloud's side alone is in test_sites.py."""

import json
import time

import pytest
from at_site import (
    GATEWAY,
    HOST,
    LISTED_S,
    REFUSED,
    TAKEN,
    AtSite,
    gateway_is_released,
    on_the_list,
    one_more_device,
    seen,
    the_site,
)
from conftest import until

ONE, TWO, DOOR = "FW-0101", "FW-0102", "FW-0103"
CONFIG = {"model": "recon", "domains": 16, "domain_bytes": 512, "local_edits": False, "audit_events": 32, "max_packet": 1920,
          "state": "a1a061e3e9e25c1f9ffc19c037de3299"}


@pytest.fixture(scope="module", autouse=True)
def released_gateway(cloud):
    gateway_is_released(cloud)
    for serial in (ONE, TWO):
        until(lambda serial=serial: seen(cloud, serial)["registration"], timeout=60)


def readings(cloud, serial):
    return cloud.one("SELECT count(*) FROM telemetry.reading WHERE serial = %s AND name = 'temp_mc'", serial)


def test_a_board_does_everything_through_its_site(cloud):
    d = seen(cloud, ONE)
    assert (d["site"], d["via"], d["access"], d["registration"]["answer"], d["version"]) == (
        "site-1", GATEWAY, "limited", "hold", "1.0.0")
    waiting = cloud.command(ONE, {"do": "ping", "expires_in_s": 60})
    cloud.released(ONE)
    assert until(lambda: cloud.command_state(ONE, waiting)["answer"], timeout=20)["do"] == "ping"
    until(lambda: readings(cloud, ONE) > 0, timeout=20)
    assert cloud.configure(ONE, {"enabled": True, "interval_s": 1}) == ("done", None)
    until(lambda: cloud.domain(ONE)["content"] == {"enabled": True, "interval_s": 1})
    n = readings(cloud, ONE)
    until(lambda: readings(cloud, ONE) >= n + 4, timeout=15)
    # Its new firmware, piece by piece, while its readings go on. test.sh makes the release.
    until(lambda: any(r["version"] == "1.1.0" for r in cloud.operator("GET", "/releases")[1]), timeout=60)
    ident = cloud.update(ONE, "1.1.0")
    until(lambda: cloud.order_state(ONE, ident) == "installed", timeout=120)
    d = seen(cloud, ONE)
    assert (d["version"], d["via"], d["registration"]["answer"], d["online"]) == ("1.1.0", GATEWAY, "stored", True)
    n = readings(cloud, ONE)
    until(lambda: readings(cloud, ONE) > n, timeout=20)
    # Each time it came the same way, and nothing was wrong with it.
    ways = cloud.db.execute("SELECT DISTINCT via::text FROM platform.registration WHERE serial = %s", (ONE,)).fetchall()
    assert ways == [(GATEWAY,)] and not cloud.alarms(ONE)


def test_a_real_board_that_raises_an_alarm_after_its_update_spares_the_next(cloud):
    """ONE has installed the version, and everything looks well. Then it refuses a change that we send it."""
    until(lambda: any(r["version"] == "1.3.0" for r in cloud.operator("GET", "/releases")[1]), timeout=60)
    r = cloud.roll_out("1.3.0", ONE, TWO, wait_s=600, no_way_back=True)
    until(lambda: cloud.rollout(r)["state"] == "watching", timeout=120)
    assert seen(cloud, ONE)["version"] == "1.3.0"
    was = cloud.domain(ONE)["content"]
    assert cloud.configure(ONE, {"enabled": "yes"}) == ("done", None)
    got = until(lambda: (x := cloud.rollout(r))["state"] == "stopped" and x, timeout=30)
    assert ONE in got["why"] and "config rejected" in got["why"]
    assert [d["order"] for d in got["devices"]] == ["installed", None] and not cloud.orders(TWO)
    assert cloud.maintainer("POST", f"/rollouts/{r}/end")[0] == 202
    # As it was, for the tests after this.
    assert cloud.operator.ask("POST", f"/devices/{ONE}/config/telemetry/resolve", {
        "how": "replace", "reported": cloud.domain(ONE)["reported"], "content": was}) == ("done", None)
    until(lambda: cloud.domain(ONE)["status"] == "ok", timeout=20)


def test_a_board_that_is_held_comes_again_and_is_quiet(cloud):
    cloud.released(TWO)
    until(lambda: readings(cloud, TWO) > 0, timeout=30)
    before = seen(cloud, TWO)["registration"]["req"]
    assert cloud.change(TWO, "hold") == ("done", None)
    until(lambda: (r := seen(cloud, TWO)["registration"])["req"] != before and r["answer"] == "hold", timeout=30)
    n = readings(cloud, TWO)
    time.sleep(6)       # longer than its interval, 5 s
    assert readings(cloud, TWO) == n
    cloud.released(TWO)
    until(lambda: readings(cloud, TWO) > n, timeout=20)


def test_the_site_itself_holds_a_device(cloud):
    """The site's broker answers here, by the list, and not the cloud."""
    with one_more_device(cloud, "T-SITE-1"), AtSite("T-SITE-1") as d:
        assert d.listens("c2d/T-SITE-1/#") == 1
        assert [d.says(f"d2c/T-SITE-1/{t}") for t in ("register", "health", "fw/get", "cfg/state")] == [TAKEN] * 4
        assert [d.says(f"d2c/T-SITE-1/{t}") for t in ("telemetry", "event", "reply")] == [REFUSED] * 3
        assert cloud.change("T-SITE-1", "release") == ("done", None)
        until(lambda: d.says("d2c/T-SITE-1/telemetry") == TAKEN)
        assert d.ends.empty()           # a release leaves its connection alone
        assert cloud.change("T-SITE-1", "hold") == ("done", None)
        d.comes_again()
        assert d.says("d2c/T-SITE-1/telemetry") == REFUSED and d.says("d2c/T-SITE-1/register") == TAKEN
        assert cloud.change("T-SITE-1", "block") == ("done", None)
        d.comes_again()
        assert d.says("d2c/T-SITE-1/register") == REFUSED


def test_a_device_reaches_nothing_but_its_own(cloud):
    with one_more_device(cloud, "T-SITE-2", "released"), AtSite("T-SITE-2") as d:
        until(lambda: d.says("d2c/T-SITE-2/telemetry") == TAKEN)
        for topic in ("d2c/FW-0101/telemetry", "d2c/site/state", "c2d/T-SITE-2/cmd", "c2d/FW-0101/cmd",
                      "$CONTROL/dynamic-security/v1"):
            assert d.says(topic) == REFUSED, topic
        # It may ask for everything, and hears its own only, while FW-0101 is at work.
        for topic in ("#", "$SYS/#", "$CONTROL/#", "$share/x/d2c/#"):
            assert d.listens(topic) <= 2
        n = cloud.one("SELECT count(*) FROM telemetry.reading WHERE serial = %s", ONE)
        until(lambda: cloud.one("SELECT count(*) FROM telemetry.reading WHERE serial = %s", ONE) > n + 2, timeout=30)
        # Something of its own, sent to it as the cloud would: the answer to its registration.
        d.says("d2c/T-SITE-2/register", json.dumps({"v": 1, "req": "0123abcd", "serial": "T-SITE-2", "app": {"version": "1.0.0"},
                                                    "client": {"version": "0.0.0", "tls": "1.3", "mqtt": "5", "max_packet": 4096},
                                                    "platform": {"model": "x"}, "config": CONFIG}).encode())
        until(lambda: any(t == "c2d/T-SITE-2/register/ack" for t, _ in list(d.heard.queue)))
        topics = {t for t, _ in list(d.heard.queue)}
        assert topics and all(t.startswith("c2d/T-SITE-2/") for t in topics), topics


def test_one_that_isnt_on_the_list_is_mute_and_the_cloud_is_told(cloud):
    with AtSite("T-DOOR-1") as d:
        d.listens("#")
        assert d.says("d2c/T-DOOR-1/register") == REFUSED
        door = until(lambda: {r["serial"]: r for r in the_site(cloud)["refused"]}.get("T-DOOR-1"), timeout=15)
        assert (door["known"], door["site"]) == (False, None)
    assert seen(cloud, DOOR)["registration"] is None
    door = until(lambda: {r["serial"]: r for r in the_site(cloud)["refused"]}.get(DOOR), timeout=15)
    assert (door["known"], door["site"]) == (True, None)


def test_a_device_that_is_moved_here_registers_and_one_that_is_taken_away_is_mute(cloud):
    with one_more_device(cloud, "T-SITE-3"):
        pass
    with AtSite("T-SITE-3") as d:
        until(lambda: d.says("d2c/T-SITE-3/register") == REFUSED)
        assert cloud.releaser.ask("PUT", "/devices/T-SITE-3/site", {"site": "site-1", "reason": "a test"})[0] == "done"
        until(lambda: d.says("d2c/T-SITE-3/register") == TAKEN)
        assert d.ends.empty()           # so the client's next try counts: it needs no new connection
        until(lambda: "T-SITE-3" not in [r["serial"] for r in the_site(cloud)["refused"]], timeout=15)
        assert cloud.releaser.ask("PUT", "/devices/T-SITE-3/site", {"site": None, "reason": "a test"})[0] == "done"
        d.comes_again()
        assert d.says("d2c/T-SITE-3/register") == REFUSED
    until(lambda: on_the_list(cloud, "T-SITE-3") is False, timeout=LISTED_S)


def test_the_cloud_is_told_who_isnt_there(cloud):
    """After five minutes, which are ten seconds here."""
    def away(serial):
        return next((a for a in the_site(cloud)["away"] if a["serial"] == serial), None)
    with one_more_device(cloud, "T-SITE-5"):
        assert until(lambda: away("T-SITE-5"), timeout=30)["last_at"] is None
        with AtSite("T-SITE-5"):
            until(lambda: not away("T-SITE-5"), timeout=15)
        assert until(lambda: away("T-SITE-5"), timeout=30)["last_at"]
    until(lambda: not away("T-SITE-5"), timeout=15)


def test_the_cloud_is_told_of_a_message_that_the_site_refused(cloud):
    """Mosquitto's own log says so. Whoever isn't on the list isn't counted: it is at the door."""
    with one_more_device(cloud, "T-SITE-6", "released"), AtSite("T-SITE-6") as d, AtSite("T-DOOR-2") as other:
        until(lambda: d.says("d2c/T-SITE-6/telemetry") == TAKEN)
        time.sleep(1.5)     # what is refused within a second after a new rule isn't counted: site_program.py, RULE_S
        assert other.says("d2c/T-DOOR-2/register") == REFUSED
        assert d.says("d2c/FW-0101/telemetry") == REFUSED
        told = until(lambda: (n := the_site(cloud)["denied"]) and n["last"][:1] == ["T-SITE-6"] and n, timeout=15)
        assert told["count"] > 0 and "T-DOOR-2" not in told["last"]
        until(lambda: "T-SITE-6" in cloud.alarms(GATEWAY).get("denied_at_site", {"detail": ""})["detail"])
        assert not cloud.alarms("T-SITE-6") and seen(cloud, "T-SITE-6")["access"] == "released"


def test_nobody_writes_lines_of_his_own_into_the_sites_log(cloud):
    """We believe that log. A device chooses the names of topics, and they are in it: with a line's end in one, it could say that
    another device came, or was refused. Mosquitto ends the connection of whoever sends such a name."""
    def forged(n):
        return f"d2c/FW-0101/a\n1: New client connected from 10.0.0.1:1 as T-FORGED-{n} (p5, c1, k60, u'T-FORGED-{n}').\n1: b"
    with one_more_device(cloud, "T-SITE-7", "released"):
        with AtSite("T-SITE-7") as d:
            d.mqtt.publish(forged(1), b"", 1)
            d.comes_again()
            d.mqtt.subscribe(forged(2), 1)
            d.comes_again()
        d = AtSite("T-SITE-7")
        d.mqtt.will_set(forged(3), b"", 1)
        d.mqtt.connect(HOST, 8883)
        d.mqtt.loop_start()
        assert d.ends.get(timeout=10)
        d.__exit__()
        with AtSite("T-DOOR-3"):        # a real one: the log was read at least as far as here
            door = until(lambda: (x := {r["serial"] for r in the_site(cloud)["refused"]}) >= {"T-DOOR-3"} and x, timeout=20)
        assert not {x for x in door if x.startswith("T-FORGED")}


def test_the_state_is_what_the_site_has(cloud):
    until(lambda: the_site(cloud)["connected"] == 2, timeout=20)
    s = the_site(cloud)
    assert (s["gateway"], s["uses_our_list"], s["refused_more"]) == (GATEWAY, True, 0)
    with one_more_device(cloud, "T-SITE-4"), AtSite("T-SITE-4"):
        until(lambda: the_site(cloud)["connected"] == 3, timeout=15)
    until(lambda: the_site(cloud)["connected"] == 2, timeout=15)
    # The two boards sent nothing that they may not.
    assert not {ONE, TWO} & {*s["denied"]["last"], *(a["serial"] for a in s["away"])}
    kinds = set(cloud.alarms(GATEWAY))
    assert not kinds & {"site_list", "no_site_state"}, kinds
