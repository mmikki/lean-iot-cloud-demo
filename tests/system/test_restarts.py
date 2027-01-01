"""Restarts, counted for each device and over the fleet (the client's cloud guide, section 5). A device says at each registration
why it started last, also when it only comes back: so each start must be counted once."""

import json

import psycopg
import pytest
from conftest import MADE, until
from test_health import body as health_body
from test_health import tell

from demo.handlers import alarm
from demo.restarts import Restarts


def says(d, reason=None, count=None, monitor=None, version="1.0.0", again=False):
    """It registers anew, or sends the same registration `again`."""
    if not again:
        boot = {k: v for k, v in (("reason", reason), ("count", count)) if v is not None}
        app = {"version": version} | ({} if monitor is None else {"monitor": monitor})
        platform = {"model": "T-BOARD"} | ({"boot": boot} if boot else {})
        d.said = d.registration(d.core.limits.announce(), app=app, platform=platform)
    with d.lock:
        d.answer = None
        d.heard = None
        d.publish("register", d.said)
    until(lambda: d.answer)


def began(cloud, device, serial, reason, count=None, **more):
    """One whose last start was before all that the test does."""
    d = device(serial)
    says(d, reason, count, **more)
    cloud.db.execute("DELETE FROM platform.restart WHERE serial = %s", (serial,))
    return d


def counted(cloud, d):
    """What is counted of it, the oldest first: why, and how many."""
    return cloud.db.execute("SELECT reason, n FROM platform.restart WHERE serial = %s ORDER BY id", (d.serial,)).fetchall()


def test_one_that_counts_its_starts(cloud, device):
    d = began(cloud, device, "T-START-COUNT", "watchdog", 5)
    says(d, "watchdog", 5)
    assert counted(cloud, d) == []          # it was only away
    says(d, "watchdog", 6)
    says(d, again=True)
    assert counted(cloud, d) == [("watchdog", 1)] and "restarts" not in cloud.alarms(d.serial)
    # Two of them never got as far as to register. We know the reason of the last one only.
    says(d, "fault", 8, version="1.1.0")
    assert counted(cloud, d) == [("watchdog", 1), ("fault", 2)]
    a = cloud.alarms(d.serial)["restarts"]
    assert "3 times" in a["detail"] and "fault" in a["detail"] and a["count"] == 1
    says(d, "fault", 9)
    assert cloud.alarms(d.serial)["restarts"]["count"] == 2


def test_one_that_doesnt_count_them(cloud, device):
    """As the client's reference applications. Another reason is a start, and so is a health report with a smaller uptime."""
    d = began(cloud, device, "T-START-REASON", "power_on")
    says(d, "power_on")
    assert counted(cloud, d) == []
    says(d, "watchdog")
    says(d, "watchdog")
    assert counted(cloud, d) == [("watchdog", 1)]
    tell(cloud, d, health_body(5000))
    tell(cloud, d, health_body(5001))
    assert counted(cloud, d) == [("watchdog", 1)]
    says(d, "watchdog")
    tell(cloud, d, health_body(20))         # the same reason as before: only this tells
    assert counted(cloud, d) == [("watchdog", 1)] * 2
    says(d, "fault")
    tell(cloud, d, health_body(5))          # the same start as the registration told of
    assert counted(cloud, d) == [("watchdog", 1)] * 2 + [("fault", 1)]
    says(d)                                 # it was started in a way that it can't tell
    says(d)
    assert counted(cloud, d)[3:] == [("unknown", 1)]


def test_one_that_restarted_itself_as_nobody_answered(cloud, device):
    d = began(cloud, device, "T-START-SILENCE", "reset")
    says(d, "reset", monitor={"restarts": 1, "silent_s": 259200})
    says(d, "reset", monitor={"restarts": 1, "silent_s": 259200})
    assert counted(cloud, d) == [("silence", 1)]
    says(d, "reset", monitor={"restarts": 3, "silent_s": 777600})
    assert counted(cloud, d) == [("silence", 1), ("silence", 2)]
    assert "silence" in cloud.alarms(d.serial)["restarts"]["detail"]


def test_healthy_starts_are_no_alarm(cloud, device):
    d = began(cloud, device, "T-START-WELL", "power_on", 0)
    for n, reason in enumerate(("reset", "update", "brownout", "unknown", "power_on"), 1):
        says(d, reason, n)
    assert sum(n for _, n in counted(cloud, d)) == 5 and "restarts" not in cloud.alarms(d.serial)


@pytest.mark.parametrize("monitor", [
    5, [], "x", {"restarts": "3"}, {"restarts": -1, "silent_s": 1}, {"restarts": True, "silent_s": 1},
    {"restarts": 1e300, "silent_s": 1}, {"silent_s": 5}])
def test_what_it_makes_up_is_no_restart(cloud, device, monitor):
    d = device("T-START-MADE-UP")
    says(d)
    says(d, monitor=monitor)
    assert counted(cloud, d) == [] and d.answer == "hold"


def test_a_hostile_device_fills_no_table(cloud, device):
    d = began(cloud, device, "T-START-MANY", "fault", 0)
    says(d, "fault", 2**32 - 1)
    assert counted(cloud, d) == [("fault", 100)]
    says(d, "fault", 1)                     # it counts anew: one, for all we know
    assert counted(cloud, d)[1:] == [("fault", 1)]
    for n in range(2, 110):
        d.publish("register", d.registration(d.core.limits.announce(), platform={"boot": {"count": n, "reason": "fault"}}))
    until(lambda: cloud.one("SELECT body->'platform'->'boot'->>'count' FROM platform.registration r JOIN platform.device d "
                            "ON d.registration = r.id WHERE d.serial = %s", d.serial) == "109", timeout=20)
    assert len(counted(cloud, d)) == 100


def test_many_devices_are_one_alarm(cloud):
    """In a transaction that is never committed: an alarm about the whole fleet would stop the rollouts of every other test."""
    with psycopg.connect(host="db", dbname="demo", user="postgres", password=MADE["passwords"]["admin"]) as db:
        db.execute("DELETE FROM platform.restart")
        restarts = Restarts(db, alarm)

        def fleets():
            row = db.execute("SELECT detail FROM platform.alarm WHERE serial = '*' AND kind = 'many_restarts' "
                             "AND closed_at IS NULL")
            return (row.fetchone() or [None])[0]
        for n in range(10):
            restarts.add(f"T-START-{n}", "watchdog", 1, "1.4.0", None)
        for n in range(20):                 # healthy ones, and a whole site, for which we have only its gateway's word
            restarts.add(f"T-START-WELL-{n}", "power_on", 1, "1.3.0", None)
        for _n in range(20):
            restarts.add("T-START-0", "watchdog", 1, "1.4.0", None)
        assert fleets() is None
        db.execute("UPDATE platform.restart SET at = at - interval '25 hours' WHERE serial = 'T-START-1'")
        for n in range(20):
            restarts.add(f"T-START-SITE-{n}", "fault", 1, "1.4.0", "T-START-GW")
        assert fleets() is None
        restarts.add("T-START-11", "silence", 1, "1.4.0", None)
        assert "11 devices" in fleets() and "1.4.0" in fleets()
        db.rollback()


def test_the_page_can_ask_by_reason_and_version(cloud, device):
    version = "9.8.7"
    for serial in ("T-START-A", "T-START-B"):
        d = began(cloud, device, serial, "power_on", 1, version=version)
        says(d, "fault", 3, version=version)
    says(d, "power_on", 4, version=version)
    status, got = cloud.operator("GET", "/restarts")
    assert status == 200 and [r for r in got if r["version"] == version] == [
        {"reason": "fault", "version": version, "restarts": 4, "devices": 2, "faulty": True},
        {"reason": "power_on", "version": version, "restarts": 1, "devices": 1, "faulty": False}], json.dumps(got)
