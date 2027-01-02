"""The whole fleet held with one switch (ACC-14): every device of the demo at once, so test.sh runs this alone.
`together` with the worker at work. Then `no_worker`, while it is stopped, and `worker_back`."""

import time

import psycopg
import pytest
from at_site import GATEWAY, LISTED_S, REFUSED, TAKEN, AtSite, gateway_is_released, on_the_list, one_more_device
from conftest import MADE, signed, until
from model_device import ModelDevice
from test_orders import says

from demo.handlers import Handlers

NOT_AUTHORIZED = 0x87
DIRECT, AT_THE_SITE = ["DEMO-0001", "FW-0002", "MODEL-0001", GATEWAY], ["FW-0101", "FW-0102"]
REAL = DIRECT + AT_THE_SITE
SITE = AT_THE_SITE[0]
ANSWERS = ("SELECT array_agg(DISTINCT r.answer) FROM platform.device d JOIN platform.registration r ON r.id = d.registration "
           "WHERE d.serial = ANY(%s)")


def hold(cloud, reason="a test"):
    status, f = cloud.operator("POST", "/fleet/hold", {"reason": reason})
    assert status == 200 and f["held"], f
    return f["last"]["id"]


def lift(cloud, per_second=5):
    last = cloud.operator("GET", "/fleet")[1]["last"]["id"]
    status, f = cloud.releaser("POST", "/fleet/lift", {"hold": last, "reason": "a test, over", "per_second": per_second})
    assert status == 200 and not f["held"], f


def all_answered(cloud, answer, serials=REAL):
    return cloud.one(ANSWERS, serials) == [answer]


def readings(cloud, serials=REAL):
    return dict(cloud.db.execute("SELECT serial, count(*) FROM telemetry.reading WHERE serial = ANY(%s) GROUP BY serial",
                                 (serials,)))


def all_send(cloud, serials=REAL):
    """One more of each."""
    before = readings(cloud, serials)

    def more():
        now = readings(cloud, serials)
        return all(now.get(s, 0) > before.get(s, 0) for s in serials)
    until(more, timeout=90)


def open_alarms(cloud):
    """Of the devices here, and of the fleet. Another test's may still come, such as for an order that runs out."""
    return set(cloud.db.execute("SELECT serial, kind FROM platform.alarm WHERE closed_at IS NULL AND (serial = ANY(%s) "
                                "OR serial LIKE 'T-FLEET-%%' OR serial = '*')", (REAL,)).fetchall())


def may_send(d):
    """What the broker says to a reading of this device's."""
    codes = []
    d.mqtt.on_publish = lambda _c, _u, _m, reason, _p: codes.append(reason.value)
    d.publish("telemetry", {"temp_mc": 1}, 1)
    return until(lambda: codes)[0] != NOT_AUTHORIZED


@pytest.fixture(scope="module")
def every_kind(cloud):
    """Released, and at work every second, but for the model: restart.py needs its configuration as it was. The gateway first, as
    the site's boards come through it."""
    gateway_is_released(cloud)
    for s in REAL:
        until(lambda s=s: cloud.operator("GET", f"/devices/{s}")[1]["online"], timeout=90)
        if cloud.operator("GET", f"/devices/{s}")[1]["access"] != "released":
            cloud.released(s)
    until(lambda: all_answered(cloud, "stored"), timeout=90)
    for s in REAL:
        if s not in (GATEWAY, "MODEL-0001"):
            assert cloud.configure(s, {"enabled": True, "interval_s": 1})[0] == "done"


SENDERS = [s for s in REAL if s != GATEWAY]


@pytest.mark.together
def test_who_may_and_what_it_answers(cloud):
    assert cloud.operator("GET", "/fleet")[1] == {"held": False, "last": None, "untold": 0}
    for who in (cloud.releaser, cloud.maintainer):
        assert who("POST", "/fleet/hold", {"reason": "x"})[0] == 403
    assert cloud.operator("POST", "/fleet/hold", {"reason": ""})[0] == 422
    assert cloud.releaser("POST", "/fleet/lift", {"hold": 1, "reason": "x"})[0] == 409


@pytest.mark.together
def test_every_device_is_held_and_gets_back_what_it_had(cloud, every_kind, device):
    all_send(cloud, SENDERS)
    told = []
    free = [device(f"T-FLEET-{n}") for n in range(8)]
    for d in free:
        cloud.released(d.serial)
    until(lambda: all(d.answer == "stored" for d in free))
    held_before, others = device("T-FLEET-HELD"), ["T-FLEET-AWAY-1", "T-FLEET-AWAY-2"]
    for board in [device(s) for s in others]:       # they say what they are, and go: their orders wait
        says(board)
        board.stop()
        until(lambda board=board: not cloud.operator("GET", f"/devices/{board.serial}")[1]["online"])
    rollout = cloud.roll_out("1.1.0", *others)
    until(lambda: cloud.orders(others[0]))
    with one_more_device(cloud, "T-FLEET-SITE", "released"), AtSite("T-FLEET-SITE") as at_site:
        until(lambda: at_site.says("d2c/T-FLEET-SITE/telemetry") == TAKEN)
        alarms = open_alarms(cloud)
        connections = cloud.one("SELECT count(*) FROM platform.presence WHERE serial = ANY(%s) AND event = 'connected'", DIRECT)

        ident, asked = hold(cloud, "something is wrong"), time.monotonic()
        until(lambda: {d.answer for d in free} == {"hold"}, timeout=2, every=0.02)
        until(lambda: not may_send(free[0]), timeout=max(0.1, asked + 4 - time.monotonic()))
        assert cloud.operator("POST", "/fleet/hold", {"reason": "x"})[0] == 409
        assert cloud.operator("POST", "/fleet/lift", {"hold": ident, "reason": "x"})[0] == 403
        f = cloud.operator("GET", "/fleet")[1]
        assert (f["last"]["reason"], f["last"]["held_by"], f["last"]["counts"], f["untold"]) == (
            "something is wrong", "operator", True, 0)
        # Every kind of device has stopped, on the connection that it has.
        until(lambda: all_answered(cloud, "hold"), timeout=5)
        time.sleep(2)       # what was on its way has arrived
        n = readings(cloud)
        time.sleep(7)       # each sends one every second, and the model every 5
        assert readings(cloud) == n
        assert all(d.ends.empty() for d in free)
        assert cloud.one("SELECT count(*) FROM platform.presence WHERE serial = ANY(%s) AND event = 'connected'",
                         DIRECT) == connections
        # Access itself is as it was. So is the way for what makes a device well: its configuration.
        assert cloud.one("SELECT count(*) FROM platform.device WHERE serial = ANY(%s) AND access = 'released'", REAL) == len(REAL)
        assert cloud.configure("DEMO-0001", {"enabled": True, "interval_s": 2})[0] == "done"
        until(lambda: (c := cloud.domain("DEMO-0001"))["status"] == "ok" and c["content"]["interval_s"] == 2, timeout=20)
        # The site lets nobody's readings in either.
        until(lambda: at_site.says("d2c/T-FLEET-SITE/telemetry") == REFUSED, timeout=20)
        assert at_site.says("d2c/T-FLEET-SITE/register") == TAKEN
        # No new orders, until somebody decides.
        r = cloud.rollout(rollout)
        assert r["state"] == "stopped" and "fleet" in r["why"] and cloud.orders(others[0])[0]["state"] == "cancelled"
        # A command waits. One who comes meanwhile, or is released, is held like the others.
        command = cloud.command(free[1].serial, {"do": "ping", "expires_in_s": 120})
        late = device("T-FLEET-LATE")
        cloud.released(late.serial)
        time.sleep(1)
        assert late.answer == "hold" and cloud.command_state(free[1].serial, command)["state"] == "waiting"
        assert open_alarms(cloud) == alarms, "to hold them is no fault of the devices'"

        for d in free:
            d.on_answer = lambda answer, d=d: told.append((time.monotonic(), answer))
        lift(cloud, per_second=4)
        until(lambda: all(d.answer == "stored" for d in [*free, late]), timeout=20)
        t = sorted(at for at, answer in told if answer == "stored")
        assert len(t) == 8 and all(b - a > 0.8 for a, b in zip(t, t[4:], strict=False)), "more than four in a second"
        assert may_send(free[0])
        until(lambda: all_answered(cloud, "stored"), timeout=90)
        all_send(cloud, SENDERS)
        until(lambda: cloud.command_state(free[1].serial, command)["state"] == "answered")
        until(lambda: at_site.says("d2c/T-FLEET-SITE/telemetry") == TAKEN, timeout=20)
        until(lambda: on_the_list(cloud, "FW-0101") is True, timeout=LISTED_S)
    # What one had before stays: held, and a rollout that somebody must decide about.
    assert held_before.answer == "hold" and not may_send(held_before)
    assert cloud.operator("GET", f"/devices/{held_before.serial}")[1]["access"] == "limited"
    assert cloud.rollout(rollout)["state"] == "stopped"
    until(lambda: cloud.operator("GET", "/fleet")[1]["last"]["restored_at"], timeout=20)
    # What this test itself did wrong: a reading from a held device, and registrations that say nothing.
    assert open_alarms(cloud) - alarms <= {(held_before.serial, "refused_publish"), ("T-FLEET-SITE", "invalid_message")}
    assert cloud.maintainer("POST", f"/rollouts/{rollout}/continue")[0] == 202
    until(lambda: cloud.rollout(rollout)["state"] == "first")       # the first ones still go first
    assert cloud.maintainer("POST", f"/rollouts/{rollout}/end")[0] == 202
    done = [(a["actor"], a["action"], a["detail"]["reason"]) for a in cloud.operator("GET", "/audit?limit=200")[1]
            if a["action"] in ("fleet_held", "fleet_lifted")]
    assert done == [("releaser", "fleet_lifted", "a test, over"), ("operator", "fleet_held", "something is wrong")]


@pytest.mark.together
def test_a_new_hold_ends_the_way_back_from_the_old_one(cloud, device):
    devices = [device(f"T-FAGAIN-{n}") for n in range(6)]
    for d in devices:
        cloud.released(d.serial)
    until(lambda: all(d.answer == "stored" for d in devices))
    first = hold(cloud)
    until(lambda: {d.answer for d in devices} == {"hold"})
    lift(cloud, per_second=1)
    hold(cloud, "again")
    until(lambda: {d.answer for d in devices} == {"hold"} and cloud.operator("GET", "/fleet")[1]["untold"] == 0)
    time.sleep(3)
    assert {d.answer for d in devices} == {"hold"}
    status, why = cloud.releaser("POST", "/fleet/lift", {"hold": first, "reason": "too late"})
    assert status == 409 and "another" in why["error"]
    lift(cloud, per_second=100)
    until(lambda: all(d.answer == "stored" for d in devices) and all_answered(cloud, "stored"), timeout=90)


@pytest.mark.together
def test_what_it_couldnt_hear_meanwhile_is_no_alarm(cloud, every_kind):
    """After hours without a word from a site and its boards. In a transaction that is never committed."""
    def alarms_after(*steps):
        with psycopg.connect(host="db", dbname="demo", user="postgres", password=MADE["passwords"]["admin"]) as db:
            db.execute("UPDATE platform.site_state SET received_at = now() - interval '5 hours', "
                       "list_at = now() - interval '5 hours'")
            db.execute("UPDATE platform.registration SET received_at = now() - interval '5 hours' WHERE serial = ANY(%s)",
                       ([GATEWAY, SITE],))
            db.execute("UPDATE platform.device SET online = true, health = 'well' WHERE serial = ANY(%s)", ([GATEWAY, SITE],))
            db.execute("UPDATE telemetry.health_report SET received_at = now() - interval '5 hours' WHERE serial = %s", (SITE,))
            db.execute("DELETE FROM platform.alarm WHERE serial = ANY(%s)", ([GATEWAY, SITE],))
            for step in steps:
                db.execute(step)
            handlers = Handlers(db, None)
            handlers.sites.look()
            handlers.health.silent()
            got = {k for k, in db.execute("SELECT kind FROM platform.alarm WHERE serial = ANY(%s)", ([GATEWAY, SITE],))}
            db.rollback()
            return got
    held = "INSERT INTO platform.fleet_hold (reason, held_by, held_at) VALUES ('x', 'operator', now() - interval '5 hours')"
    lifted = "UPDATE platform.fleet_hold SET lifted_by = 'releaser', lift_reason = 'x', per_second = 5 WHERE lifted_at IS NULL"
    long_ago = "UPDATE platform.fleet_hold SET lifted_at = now() - interval '5 hours'"
    assert alarms_after(long_ago) == {"no_site_state", "no_health"}
    assert "no_site_state" not in alarms_after(held)
    assert alarms_after(held, lifted) == set()


@pytest.mark.no_worker
def test_it_counts_without_the_worker(cloud):
    """The broker reads the switch itself. Nobody can tell the devices, so they go on, and are refused."""
    until(lambda: cloud.operator("GET", "/health")[1]["worker"] is False, timeout=20)
    serial = "T-FLEET-ALONE"
    cloud.db.execute("INSERT INTO platform.device (serial, expected, access) VALUES (%s, true, 'released') "
                     "ON CONFLICT (serial) DO UPDATE SET access = 'released'", (serial,))
    d = ModelDevice(serial, signed(serial))
    d.start()
    try:
        until(lambda: d.connections.qsize())
        assert may_send(d)
        hold(cloud)
        asked = time.monotonic()
        until(lambda: not may_send(d))
        assert time.monotonic() - asked < 4
        assert cloud.operator("GET", "/fleet")[1]["untold"] > 0
    finally:
        d.stop()


@pytest.mark.worker_back
def test_the_worker_tells_them_when_it_is_back(cloud):
    until(lambda: all_answered(cloud, "hold"), timeout=60)
    until(lambda: cloud.operator("GET", "/fleet")[1]["untold"] == 0)
    assert not [a for a in open_alarms(cloud) if a[0] in REAL and a[1] == "refused_publish"]
    lift(cloud)
    until(lambda: all_answered(cloud, "stored"), timeout=120)
    all_send(cloud, SENDERS)
