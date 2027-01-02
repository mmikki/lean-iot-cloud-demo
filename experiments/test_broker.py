"""docs/architecture.md, section 7: experiments 1 to 3, on the real EMQX and
PostgreSQL."""
import json
import os
import ssl

import httpx
import psycopg
import pytest

from client import Client

ADMIN = os.environ["ADMIN_DSN"]
API = httpx.Client(base_url="http://emqx:18083/api/v5", auth=("worker", os.environ["EMQX_API_SECRET"]))


@pytest.fixture
def db():
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute("TRUNCATE platform.device CASCADE")
        yield c


def access(db, serial, value):
    db.execute("INSERT INTO platform.device (serial, expected, access) VALUES (%s, true, %s) "
               "ON CONFLICT (serial) DO UPDATE SET access = excluded.access", (serial, value))


def worker(**kw):
    return Client("backend-worker", 8884, **kw)


def test_rules_come_from_the_database(db):
    access(db, "SN-1", "limited")
    d = Client("device-SN-1")
    assert d.connected == 0
    assert d.pub("d2c/SN-1/register") and d.pub("d2c/SN-1/cfg/state") and d.sub("c2d/SN-1/#")
    assert d.pub("d2c/SN-1/health") and not d.pub("d2c/SN-2/health") and not d.pub("d2c/SN-1/health/x")
    assert not d.pub("d2c/SN-1/telemetry") and not d.pub("d2c/SN-2/register") and not d.sub("c2d/SN-2/#")
    assert not d.sub("#") and not d.sub("$SYS/#") and not d.pub("c2d/SN-1/cmd")
    access(db, "SN-1", "released")
    assert d.pub("d2c/SN-1/telemetry") and not d.pub("d2c/SN-2/telemetry")
    access(db, "SN-1", "limited")
    assert not d.pub("d2c/SN-1/telemetry")
    d.close()


def test_unknown_is_limited_and_blocked_gets_nothing(db):
    d = Client("device-SN-2")
    assert d.pub("d2c/SN-2/register") and not d.pub("d2c/SN-2/telemetry")
    access(db, "SN-2", "blocked")
    assert not d.pub("d2c/SN-2/register") and not d.sub("c2d/SN-2/#")
    d.close()


def test_a_device_named_as_the_back_end_gets_none_of_its_rights(db):
    d = Client("device-worker")
    assert not d.sub("d2c/#") and not d.pub("c2d/SN-1/cmd")
    assert d.pub("d2c/worker/register")         # only what any device may
    d.close()


def test_a_wildcard_in_a_name_opens_nothing(db):
    d = Client("device-hash")
    assert not d.pub("d2c/SN-1/register") and not d.sub("c2d/#")
    d.close()


def test_each_ca_opens_only_its_own_listener(db):
    for cert, port in (("device-worker", 8884), ("backend-worker", 8883)):
        try:
            assert Client(cert, port).connected != 0
        except (ssl.SSLError, ConnectionError, OSError):
            pass
    i = Client("backend-intruder", 8884)
    assert not i.sub("d2c/#") and not i.pub("c2d/SN-1/cmd")
    i.close()


def test_the_worker_hears_devices_and_answers_them(db):
    access(db, "SN-1", "released")
    w, d = worker(), Client("device-SN-1")
    assert w.sub("d2c/#") and d.sub("c2d/SN-1/#")
    assert d.pub("d2c/SN-1/telemetry", b"1") and w.got() == ("d2c/SN-1/telemetry", b"1")
    assert w.pub("c2d/SN-1/cmd", b"2") and d.got() == ("c2d/SN-1/cmd", b"2")
    w.close(), d.close()


def test_hold_ends_the_session_and_what_was_queued(db):
    access(db, "SN-3", "released")
    d = Client("device-SN-3", clean=False)
    assert d.sub("c2d/SN-3/#")
    access(db, "SN-3", "limited")
    r = API.delete("/clients/d:SN-3")
    assert r.status_code == 204, r.text
    assert d.event("disconnect") is not None
    assert API.get("/clients/d:SN-3").status_code == 404
    d.close()


def test_blocked_is_refused_at_the_next_connection_and_can_be_undone(db):
    d = Client("device-SN-3")
    r = API.post("/banned", json={"as": "username", "who": "SN-3", "by": "worker", "reason": "test", "until": "infinity"})
    assert r.status_code == 200, r.text
    API.delete("/clients/d:SN-3")
    assert d.event("disconnect") is not None
    d.close()
    again = Client("device-SN-3")
    assert again.connected == 0x8A, again.connected      # banned: a reason code, so the device backs off
    again.close()
    assert API.delete("/banned/username/SN-3").status_code == 204
    back = Client("device-SN-3")
    assert back.connected == 0
    back.close()


def sends(d, n, payload=b"x"):
    """How many of `n` messages at once the broker takes, and how many it refuses as too many (0x97)."""
    for _ in range(n):
        d.c.publish("d2c/SN-1/telemetry", payload, 1)
    answers = [d.event("pub", 20) for _ in range(n)]
    assert set(answers) <= {0, 0x10, 0x97}, set(answers)        # 0x10: taken, and nobody listens
    return n - answers.count(0x97), answers.count(0x97)


def test_a_flood_is_refused_and_a_gateway_that_catches_up_is_not(db):
    """EMQX doesn't slow a connection down, as its website says: it refuses messages, and with QoS 0 it drops them unsaid."""
    access(db, "SN-1", "released")
    access(db, "SN-2", "released")
    d, other = Client("device-SN-1"), Client("device-SN-2")
    # A minute's worth at once, which the demo's gateway may send after an outage (device/run_devices.py).
    assert sends(d, 3000) == (3000, 0)
    taken, refused = sends(d, 3000)
    assert taken < 1500 and refused > 1500
    assert other.pub("d2c/SN-2/telemetry")      # each connection has its own limit
    d.close(), other.close()


def test_a_flood_of_large_messages_is_refused_too(db):
    access(db, "SN-1", "released")
    d = Client("device-SN-1")
    assert sends(d, 120, b"x" * 100_000) == (120, 0)
    taken, refused = sends(d, 120, b"x" * 100_000)
    assert taken < 60 and refused > 60
    d.close()


def test_the_worker_sees_who_comes_and_goes_and_a_clone(db):
    w = worker()
    assert w.sub("$SYS/brokers/+/clients/#")
    seen = []

    def wait_for(what, reason=None):
        while (m := w.got(5)) is not None:
            body = json.loads(m[1])
            seen.append((m[0].removeprefix("$SYS/brokers/").replace("d:", "").rsplit("/", 2)[1:], body.get("reason")))
            if seen[-1] == (["SN-1", what], reason):
                return body
        raise AssertionError((what, reason, seen))

    first = Client("device-SN-1")
    body = wait_for("connected")
    assert body["username"] == "SN-1"
    clone = Client("device-SN-1")               # the same identity, from elsewhere
    assert first.event("disconnect") == 0x8E    # session taken over: both sides are told
    try:
        wait_for("disconnected", "discarded")
    finally:
        print("events:", seen, body)
        first.c.loop_stop()
    clone.close()
    wait_for("disconnected", "normal")
    d = Client("device-SN-2")
    assert not d.sub("$SYS/brokers/+/clients/#")
    d.close(), w.close()
