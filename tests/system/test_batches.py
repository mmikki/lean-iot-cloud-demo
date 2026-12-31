"""Many devices held, released, shut out or let in again, at a pace (ACC-9)."""

import datetime as dt
import time

import psycopg
import pytest
from conftest import MADE, signed, until

from demo.batches import Batches
from demo.broker import BrokerAway, BrokerError
from demo.handlers import Handlers
from demo.requests import Requests

BANNED = 0x8A


@pytest.fixture
def many(cloud, device):
    def make(name, n):
        devices = [device(f"T-{name}-{i}") for i in range(n)]
        for d in devices:
            cloud.released(d.serial)
        until(lambda: all(d.answer == "stored" for d in devices))
        return devices
    return make


def start(cloud, action, devices, per_second=5, reason="a test"):
    who = cloud.operator if action == "hold" else cloud.releaser
    status, b = who("POST", "/batches", {"action": action, "reason": reason, "per_second": per_second,
                                         "devices": [getattr(d, "serial", d) for d in devices]})
    assert status == 202, b
    return b["id"]


def batch(cloud, ident):
    return next(b for b in cloud.operator("GET", "/batches?limit=200")[1] if b["id"] == ident)


def over(cloud, ident, timeout=30):
    b = until(lambda: (b := batch(cloud, ident))["finished_at"] and b, timeout=timeout)
    return b, {d["serial"]: (d["state"], d["result"]) for d in b["devices"]}


def access(cloud, d):
    return cloud.one("SELECT access::text FROM platform.device WHERE serial = %s", getattr(d, "serial", d))


def test_hold_counts_at_once_and_the_connections_end_at_the_pace(cloud, many):
    devices = many("BHOLD", 6)
    ends = {}
    for d in devices:
        gone = d.mqtt.on_disconnect
        d.mqtt.on_disconnect = lambda *a, s=d.serial, g=gone: (ends.setdefault(s, time.monotonic()), g(*a))
    ident = start(cloud, "hold", devices, per_second=2)
    until(lambda: {access(cloud, d) for d in devices} == {"limited"}, timeout=5, every=0.05)
    assert len(ends) <= 2, "the rules must be narrower before the connections end"
    assert devices[-1].answer == "hold"         # told, on the connection that it still has
    _, states = over(cloud, ident)
    assert set(states.values()) == {("done", None)}
    until(lambda: len(ends) == 6 and all(d.answer == "hold" for d in devices))
    t = sorted(ends.values())
    assert all(b - a > 0.8 for a, b in zip(t, t[2:], strict=False)), "more than two in a second"
    assert not any("refused_publish" in cloud.alarms(d.serial) for d in devices)


def test_release_goes_at_the_pace_and_can_be_ended(cloud, device):
    devices = [device(f"T-BREL-{i}") for i in range(6)]
    ident = start(cloud, "release", devices, per_second=1)
    until(lambda: devices[1].answer == "stored")
    assert cloud.operator("POST", f"/batches/{ident}/end")[0] == 403
    assert cloud.releaser("POST", f"/batches/{ident}/end")[0] == 202
    b, states = over(cloud, ident)
    assert (b["state"], b["ended_by"]) == ("ended", "releaser")
    assert states[devices[0].serial] == ("done", None) and states[devices[-1].serial] == ("skipped", "The batch was ended")
    assert access(cloud, devices[0]) == "released" and access(cloud, devices[-1]) == "limited"
    assert cloud.releaser("POST", f"/batches/{ident}/end")[0] == 409


def test_shut_out_and_let_in_again(cloud, device):
    tls = {n: signed(f"T-BBLOCK-{n}") for n in range(3)}
    devices = [device(f"T-BBLOCK-{n}", tls=t) for n, t in tls.items()]
    _, states = over(cloud, start(cloud, "block", devices))
    assert set(states.values()) == {("done", None)}
    for d in devices:
        until(lambda d=d: BANNED in list(d.connections.queue), timeout=15)
        d.stop()
    # A hold is less than that, and a release isn't enough.
    assert {s for s, _ in over(cloud, start(cloud, "hold", devices))[1].values()} == {"failed"}
    assert {s for s, _ in over(cloud, start(cloud, "release", devices))[1].values()} == {"failed"}
    assert set(over(cloud, start(cloud, "unblock", devices))[1].values()) == {("done", None)}
    assert device("T-BBLOCK-0", tls=tls[0]).answer == "hold"


def test_a_hold_after_the_batch_wins(cloud, device):
    devices = [device(f"T-BNEW-{i}") for i in range(4)]
    ident = start(cloud, "release", devices, per_second=1)
    assert cloud.change(devices[-1].serial, "hold") == ("done", None)
    _, states = over(cloud, ident)
    assert states[devices[-1].serial][0] == "skipped" and access(cloud, devices[-1]) == "limited"
    assert states[devices[0].serial] == ("done", None)


def test_a_newer_hold_wins_over_an_older_release_carried_out_later(cloud, device):
    """The release reaches some of them in the second between the hold's word and its rules."""
    devices = [device(f"T-BRACE-{i}") for i in range(8)]
    older = start(cloud, "release", devices, per_second=5)
    newer = start(cloud, "hold", devices, per_second=100)
    over(cloud, older)
    _, states = over(cloud, newer)
    assert set(states.values()) == {("done", None)}
    assert {access(cloud, d) for d in devices} == {"limited"}


def test_one_that_fails_stops_nobody(cloud, device):
    devices = [device(f"T-BFAIL-{i}") for i in range(3)]
    assert cloud.change(devices[1].serial, "block") == ("done", None)
    b, states = over(cloud, start(cloud, "release", devices))
    assert [states[d.serial][0] for d in devices] == ["done", "failed", "done"] and b["state"] == "done"
    assert "shut out" in states[devices[1].serial][1]


class Broker:
    """In place of EMQX's API: `says` for each device that it is asked about."""
    def __init__(self):
        self.says, self.ended = {}, []

    def end_session(self, serial):
        if serial in self.says:
            raise self.says[serial]
        self.ended.append(serial)


def test_without_the_brokers_api_it_waits_and_one_refusal_stops_nobody(cloud):
    """In a transaction that is never committed, so the real worker doesn't see this batch."""
    with psycopg.connect(host="db", dbname="demo", user="postgres", password=MADE["passwords"]["admin"]) as db:
        names = [f"T-BAWAY-{n}" for n in range(3)]
        for s in names:
            db.execute("INSERT INTO platform.device (serial, expected, access) VALUES (%s, true, 'released')", (s,))
        ident = db.execute("INSERT INTO platform.batch (action, reason, per_second, created_by) "
                           "VALUES ('hold', 'x', 5, 'operator') RETURNING id").fetchone()[0]
        for n, s in enumerate(names):
            db.execute("INSERT INTO platform.batch_device (batch, serial, position) VALUES (%s, %s, %s)", (ident, s, n))
        broker = Broker()
        b = Batches(db, Requests(db, Handlers(db, None), broker))
        b.step()
        db.execute("UPDATE platform.batch SET stage_at = now() - interval '2 seconds' WHERE id = %s", (ident,))
        b.step()

        def now():
            return db.execute("SELECT array_agg(p.state ORDER BY position), array_agg(DISTINCT d.access::text) "
                              "FROM platform.batch_device p JOIN platform.device d USING (serial) "
                              "WHERE batch = %s", (ident,)).fetchone()

        def ended():        # a batch of another test may be open too: step() goes on with that one as well
            return [s for s in broker.ended if s in names]
        broker.says = {names[0]: BrokerAway("no answer")}
        b.step()
        assert now() == (["waiting"] * 3, ["limited"]) and ended() == []
        broker.says = {names[1]: BrokerError("no")}
        b.not_before = 0
        b.step()
        assert now()[0] == ["done", "failed", "done"] and ended() == [names[0], names[2]]
        assert db.execute("SELECT state FROM platform.batch WHERE id = %s", (ident,)).fetchone() == ("done",)
        db.rollback()


def test_an_older_request_doesnt_undo_a_newer_hold(cloud):
    """As when the worker was away: the release waited, and a newer hold was carried out first."""
    with psycopg.connect(host="db", dbname="demo", user="postgres", password=MADE["passwords"]["admin"]) as db:
        serial = "T-BOLD-1"
        db.execute("INSERT INTO platform.device (serial, expected) VALUES (%s, true)", (serial,))
        requests = Requests(db, Handlers(db, None), Broker())
        now = db.execute("SELECT now()").fetchone()[0]
        assert requests.carry_out("hold", serial, {"reason": "x"}, "operator", now)[1:] == ("done", None)
        older = now - dt.timedelta(seconds=1)
        assert requests.carry_out("release", serial, {"reason": "x"}, "releaser", older)[1:] \
            == ("failed", "Something else was asked for it since")
        assert db.execute("SELECT access::text FROM platform.device WHERE serial = %s", (serial,)).fetchone() == ("limited",)
        db.rollback()


def test_one_request_doesnt_wait_for_a_batch(cloud, device):
    cloud.db.execute("INSERT INTO platform.device (serial, expected) SELECT 'T-BMANY-' || n, true FROM generate_series(1, 30) n "
                     "ON CONFLICT DO NOTHING")
    d = device("T-BONE-1")
    ident = start(cloud, "release", [f"T-BMANY-{n}" for n in range(1, 31)], per_second=1)
    asked = time.monotonic()
    cloud.released(d.serial)
    assert time.monotonic() - asked < 3 and batch(cloud, ident)["finished_at"] is None
    assert cloud.releaser("POST", f"/batches/{ident}/end")[0] == 202


def test_only_who_may_and_only_what_makes_sense(cloud):
    one = {"reason": "x", "devices": ["DEMO-0003"]}
    for action in ("release", "block", "unblock"):
        assert cloud.operator("POST", "/batches", {"action": action, **one})[0] == 403
    assert cloud.releaser("POST", "/batches", {"action": "hold", **one})[0] == 403
    assert cloud.maintainer("POST", "/batches", {"action": "hold", **one})[0] == 403
    def bad(**more):
        return cloud.operator("POST", "/batches", {"action": "hold", **one, **more})[0]
    assert bad(devices=["NO-SUCH"]) == 404
    assert {bad(devices=[]), bad(devices=["DEMO-0003"] * 2), bad(devices=[f"D-{n}" for n in range(201)]),
            bad(per_second=0), bad(per_second=101), bad(reason=""), bad(surprise=1)} == {422}
    assert cloud.releaser("POST", "/batches/999999/end")[0] == 404


def test_the_real_client_is_held_and_comes_back_at_once(cloud):
    """The order counts: one whose message is refused, and whose connection then ends, stays away for up to 10 minutes."""
    serial = "DEMO-0003"
    before = access(cloud, serial)
    if before != "released":
        cloud.released(serial)
    until(lambda: cloud.one("SELECT r.answer = 'stored' FROM platform.device d "
                            "JOIN platform.registration r ON r.id = d.registration WHERE d.serial = %s", serial), timeout=30)
    assert cloud.configure(serial, {"enabled": True, "interval_s": 1})[0] == "done"
    readings = "SELECT count(*) FROM telemetry.reading WHERE serial = %s"
    n = cloud.one(readings, serial)
    until(lambda: cloud.one(readings, serial) > n + 3, timeout=30)
    # After three that aren't there, so that its rules are narrow for three seconds before its connection ends.
    before_it = [f"T-BREAL-{n}" for n in range(3)]
    for s in before_it:
        cloud.db.execute("INSERT INTO platform.device (serial, expected) VALUES (%s, true) ON CONFLICT DO NOTHING", (s,))
    ident = start(cloud, "hold", [*before_it, serial], per_second=1)
    _, states = over(cloud, ident)
    assert states[serial] == ("done", None)
    until(lambda: cloud.one("SELECT d.online AND r.answer = 'hold' AND r.received_at > b.finished_at - interval '1 second' "
                            "FROM platform.device d JOIN platform.registration r ON r.id = d.registration, platform.batch b "
                            "WHERE d.serial = %s AND b.id = %s", serial, ident), timeout=10)
    assert "refused_publish" not in cloud.alarms(serial)
    cloud.change(serial, "release" if before == "released" else "hold")
