"""The readings of a site in batches, from its gateway's store (docs/site.md, section 5.5): the cloud's side. The gateway and its
store are in Python here, so a test can also make them do what real ones wouldn't."""

import itertools
import json
import os
import queue
import time

import dcbor
import pytest
import test_sites
from conftest import until

site = test_sites.site          # the fixture
released, readings, seen = test_sites.released, test_sites.readings, test_sites.seen
CUT_MS = 600_000                # the readings here are ten minutes old, as after a cut link


def now_ms():
    return int(time.time() * 1000)


class Store:
    def __init__(self, gateway, name=None):
        self.gateway, self.name = gateway, name or os.urandom(8)
        self.seqs, self.ids = itertools.count(1), itertools.count(1)

    def reading(self, serial, body, at=None, rest="telemetry", seq=None, content_type=None):
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
        return [next(self.seqs) if seq is None else seq, f"{serial}/{rest}", at, body] + ([content_type] if content_type else [])

    def sends(self, *readings):
        """A batch, and what the cloud answers, checked against its own batch."""
        ident = next(self.ids)
        self.again(dcbor.encode({"v": 1, "store": self.name, "id": ident, "readings": list(readings)}))
        answer = dcbor.decode(self.gateway.batch_answers.get(timeout=10))
        assert (answer.pop("v"), answer.pop("store"), answer.pop("id")) == (1, self.name, ident)
        return {r["seq"]: r["why"] for r in answer.pop("refused", [])} if not answer.keys() - {"refused"} else answer

    def again(self, batch):
        self.batch = batch
        self.gateway.publish("fwd/site/batch", batch, 1)


def been_there(cloud, s, minutes=60):
    """As if the site's devices had been what they are for an hour."""
    cloud.db.execute("UPDATE platform.device_time t SET since = since - make_interval(mins => %s) FROM platform.device d "
                     "WHERE d.serial = t.serial AND d.site = %s AND t.until IS NULL", (minutes, s.name))


@pytest.fixture
def one(cloud, site):
    """A site with a store, and a board that was released an hour ago."""
    s = site()
    s.board, s.store = released(cloud, s.boards[0]), Store(s.gateway)
    been_there(cloud, s)
    return s


def apart(cloud, gateway):
    return {topic: why for topic, why in cloud.db.execute(
        "SELECT topic, apart FROM telemetry.site_reading WHERE gateway = %s AND apart IS NOT NULL", (gateway.serial,))}


def test_each_reading_counts_once_with_the_time_that_it_has(cloud, one):
    b, store, at = one.board.serial, one.store, now_ms() - CUT_MS
    assert store.sends(*(store.reading(b, {"temp_mc": 20000 + n}, at + n * 1000) for n in range(50))) == {}
    assert readings(cloud, b) == 50
    first = store.batch
    store.again(first)              # the answer was lost: the same bytes, and the same answer
    assert "refused" not in dcbor.decode(one.gateway.batch_answers.get(timeout=10))
    # Cut into two batches, as a store may do, and with a new one among them.
    old = dcbor.decode(first)["readings"]
    assert store.sends(*old[:25], store.reading(b, {"temp_mc": 1}, at + 60_000)) == {} == store.sends(*old[25:])
    assert readings(cloud, b) == 51
    assert cloud.one("SELECT min(extract(epoch FROM at) * 1000)::bigint FROM telemetry.reading WHERE serial = %s", b) == at
    assert cloud.one("SELECT min(received_at) > now() - interval '1 minute' FROM telemetry.reading WHERE serial = %s", b)
    points = cloud.operator("GET", f"/devices/{b}/telemetry?name=temp_mc&minutes=30&points=1000")[1]["points"]
    # Each in its place, and not in one heap. A point is the newest reading of 1.8 seconds.
    assert len(points) >= 20 and points[0][1] in (20000, 20001)
    assert cloud.operator("GET", f"/devices/{b}/telemetry?name=temp_mc&minutes=5")[1]["points"] == []
    assert not cloud.alarms(one.gateway.serial) and not cloud.alarms(b)


def test_a_store_is_part_of_a_readings_name(cloud, one):
    """A new disk begins again at 1."""
    b, at = one.board.serial, now_ms() - CUT_MS
    for n in range(2):
        store = Store(one.gateway)
        assert store.sends(store.reading(b, {"temp_mc": n}, at, seq=1)) == {}
    assert readings(cloud, b) == 2


def test_a_copy_of_a_store_is_noticed(cloud, one):
    b, store, at = one.board.serial, one.store, now_ms() - CUT_MS
    assert store.sends(store.reading(b, {"temp_mc": 1}, at, seq=7)) == {}
    copy = Store(one.gateway, store.name)
    for other in (copy.reading(b, {"temp_mc": 2}, at, seq=7), copy.reading(b, {"temp_mc": 1}, at + 1, seq=7),
                  copy.reading(b, {"temp_mc": 1}, at, rest="event", seq=7)):
        assert copy.sends(other, copy.reading(b, {"temp_mc": 3}, at)) == {7: "conflict"}
    assert readings(cloud, b) == 4 and "store_is_a_copy" in cloud.alarms(one.gateway.serial)
    values = [v for v, in cloud.db.execute("SELECT value FROM telemetry.reading WHERE serial = %s ORDER BY value", (b,))]
    assert values == [1, 3, 3, 3]           # the first one stays as it was


def test_what_the_cloud_will_never_take(cloud, one):
    b, store, at = one.board.serial, one.store, now_ms() - CUT_MS
    before = seen(cloud, b)["registration"]["req"]
    wrong = ["register", "cfg/state", "health", "reply", "fw/get", "check"]
    sent = [store.reading(b, {}, at, rest=rest) for rest in wrong] + [store.reading("site", {}, at, rest="batch")]
    big = store.reading(b, b'{"temp_mc": 1}' + b" " * 3000, at)
    assert store.sends(*sent, big, store.reading(b, {"temp_mc": 5}, at)) == {r[0]: "topic" for r in sent} | {big[0]: "too_large"}
    assert readings(cloud, b) == 1 and seen(cloud, b)["registration"]["req"] == before


def test_what_may_not_count_is_kept_apart_and_the_rest_goes_on(cloud, site, one):
    """No single device can stop its site."""
    other = site()
    victim = released(cloud, other.boards[0]).serial
    been_there(cloud, other)
    b, store, at = one.board.serial, one.store, now_ms() - CUT_MS
    assert store.sends(
        store.reading(victim, {"temp_mc": 99}, at), store.reading("T-NEVER-SEEN", {"temp_mc": 99}, at),
        store.reading("DEMO-0001", {"temp_mc": 99}, at), store.reading(other.gateway.serial, {"temp_mc": 99}, at),
        store.reading(b, b"\x00\xff", at, rest="event", content_type="a\x7fb"),
        store.reading(b, {"temp_mc": 99}, at, rest="vibration"),
        store.reading(b, {"temp_mc": 5}, at), store.reading(one.gateway.serial, {"temp_mc": 6}, at)) == {}
    assert apart(cloud, one.gateway) == {
        f"{victim}/telemetry": "not_of_the_site", "T-NEVER-SEEN/telemetry": "not_of_the_site",
        "DEMO-0001/telemetry": "not_of_the_site", f"{other.gateway.serial}/telemetry": "not_of_the_site",
        f"{b}/event": "unreadable", f"{b}/vibration": "unreadable"}
    assert readings(cloud, victim) == 0 and readings(cloud, b) == 1 == readings(cloud, one.gateway.serial)
    assert cloud.operator("GET", "/devices/T-NEVER-SEEN")[0] == 404 and not cloud.alarms(victim)
    alarm = cloud.alarms(one.gateway.serial)["readings_apart"]
    assert alarm["count"] == 1 and "6 readings" in alarm["detail"] and victim in alarm["detail"]
    store.again(store.batch)        # again: no new alarm
    one.gateway.batch_answers.get(timeout=10)
    assert cloud.alarms(one.gateway.serial)["readings_apart"]["count"] == 1
    got = next(x for x in cloud.operator("GET", "/sites?limit=200")[1] if x["name"] == one.name)
    assert got["apart"] == 6


def test_a_held_devices_readings_are_kept_apart_and_those_from_before_count(cloud, one):
    """Whatever the gateway does. Its readings from before the hold were on their way, or waited in the store."""
    b, store, g = one.board.serial, one.store, one.gateway
    g.program_runs = False
    assert cloud.change(b, "hold") == ("done", None)
    assert store.sends(store.reading(b, {"temp_mc": 1}, now_ms() - CUT_MS), store.reading(b, {"temp_mc": 2}, now_ms()),
                       store.reading(b, {"temp_mc": 3}, None)) == {}
    assert cloud.db.execute("SELECT value FROM telemetry.reading WHERE serial = %s", (b,)).fetchall() == [(1,)]
    assert apart(cloud, g) == {f"{b}/telemetry": "held"}


def test_a_device_that_moved_has_its_readings_from_before(cloud, site, one):
    """By the site that it had at the reading's time. Afterwards its old gateway speaks for it no more."""
    new, b, store, at = site(), one.board.serial, one.store, now_ms()
    assert test_sites.move(cloud, b, new.name) == ("done", None)
    later = Store(new.gateway)
    assert store.sends(store.reading(b, {"temp_mc": 1}, at - CUT_MS), store.reading(b, {"temp_mc": 2}, now_ms() + 2000)) == {}
    assert later.sends(later.reading(b, {"temp_mc": 3}, at - CUT_MS), later.reading(b, {"temp_mc": 4}, now_ms())) == {}
    assert cloud.db.execute("SELECT value FROM telemetry.reading WHERE serial = %s ORDER BY 1", (b,)).fetchall() == [(1,), (4,)]


def test_a_wrong_clock(cloud, one):
    """A reading without a time, or from the future, has the time of its arrival. One from 1970 is nobody's here."""
    b, store = one.board.serial, one.store
    assert store.sends(*(store.reading(b, {"temp_mc": 1}, at) for at in (None, now_ms() + CUT_MS, 2**53 - 1))) == {}
    assert cloud.one("SELECT count(*) FROM telemetry.reading WHERE serial = %s AND at = received_at", b) == 3
    assert store.sends(store.reading(b, {"temp_mc": 1}, 0)) == {}
    assert readings(cloud, b) == 3 and apart(cloud, one.gateway) == {f"{b}/telemetry": "not_of_the_site"}


def test_what_is_kept_apart_has_a_limit(cloud, one):
    """Otherwise a gateway that somebody has broken into could fill the database."""
    for _ in range(3):
        assert one.store.sends(*(one.store.reading("T-X", b"x", 0) for _ in range(400))) == {}
    kept = "SELECT count(*) FILTER (WHERE payload IS NOT NULL), count(*) FROM telemetry.site_reading WHERE gateway = %s"
    assert cloud.db.execute(kept, (one.gateway.serial,)).fetchone() == (1000, 1200)


@pytest.mark.parametrize("make", [
    lambda s: {"v": 2, "store": s.name, "id": 1, "readings": [s.reading("T-X", {}, 0)]},
    lambda s: {"v": 1, "store": s.name, "id": 1, "readings": []},
    lambda s: {"v": 1, "store": b"short", "id": 1, "readings": [s.reading("T-X", {}, 0)]},
    lambda s: {"v": 1, "store": s.name, "id": 1, "readings": [[1, "T-X/telemetry", 0, "text"]]},
    lambda s: {"v": 1, "store": s.name, "id": 1, "readings": [[1, "T-X/#", 0, b"{}"]]},
    lambda s: {"v": 1, "store": s.name, "id": 1, "readings": [[2**63, "T-X/telemetry", 0, b"{}"]]}])
def test_what_is_no_batch_isnt_answered(cloud, site, make):
    """The store keeps it. And the worker goes on."""
    g = site(0).gateway
    store = Store(g)
    store.again(dcbor.encode(make(store)))
    until(lambda: "invalid_message" in cloud.alarms(g.serial))
    assert store.sends(store.reading(g.serial, {"temp_mc": 1}, now_ms())) == {}
    assert g.batch_answers.empty()


def test_only_a_sites_gateway_may_send_one(cloud, device):
    d = device("T-NO-STORE")
    d.batch_answers = queue.Queue()
    cloud.released(d.serial)
    until(lambda: d.answer == "stored")
    store = Store(d)
    store.again(dcbor.encode({"v": 1, "store": store.name, "id": 1, "readings": [store.reading(d.serial, {"temp_mc": 1}, None)]}))
    until(lambda: "invalid_message" in cloud.alarms(d.serial))
    assert readings(cloud, d.serial) == 0


def test_the_cloud_knows_how_the_store_is(cloud, site):
    g = site(0).gateway
    store = {"store": os.urandom(8), "waiting": 20, "oldest_s": 30, "delay_ms": None, "used_pct": 3,
             "dropped": {"full": 0, "expired": 0, "too_large": 0}, "set_aside": 0}

    def tells(**more):
        g.state(store=store | more)
        names = ("waiting", "oldest_s", "used_pct")
        want = [(store | more)[n] for n in names]
        return until(lambda: next((x for x in cloud.operator("GET", "/sites?limit=200")[1] if x["gateway"] == g.serial
                                   and x["store"] and [x["store"][n] for n in names] == want), None))

    def alarm(kind):
        a = cloud.alarms(g.serial).get(kind)
        return a and (a["count"], a["detail"])
    assert "store" not in tells()["store"] and not cloud.alarms(g.serial)
    tells(oldest_s=8000)
    assert alarm("store_waits")[0] == 1
    tells(oldest_s=8001, used_pct=85)
    assert alarm("store_waits")[0] == 1                     # the same one
    tells(oldest_s=10)
    assert alarm("store_waits")[1].startswith("Over, ")
    tells(waiting=21, dropped={"full": 5, "expired": 2, "too_large": 0}, set_aside=1)
    n, detail = alarm("readings_lost")
    assert n == 1 and "5" in detail and "2" in detail
    tells(waiting=22, dropped={"full": 5, "expired": 2, "too_large": 0}, set_aside=1)
    assert alarm("readings_lost")[0] == 1                   # no more of them
    store["store"] = os.urandom(8)                          # a new disk counts from 0
    tells(waiting=23, dropped={"full": 1, "expired": 0, "too_large": 0})
    assert alarm("readings_lost")[0] == 2


def test_a_batch_shows_that_a_device_is_alive(cloud, one):
    b = one.board.serial
    cloud.db.execute("UPDATE platform.device SET seen_at = now() - interval '1 day' WHERE serial = %s", (b,))
    at = now_ms() - CUT_MS
    assert one.store.sends(one.store.reading(b, {"temp_mc": 1}, at), one.store.reading(b, {"temp_mc": 1}, at - 5000)) == {}
    assert cloud.one("SELECT (extract(epoch FROM seen_at) * 1000)::bigint FROM platform.device WHERE serial = %s", b) == at
    assert one.store.sends(one.store.reading(b, {"temp_mc": 1}, at - 9000)) == {}
    assert cloud.one("SELECT (extract(epoch FROM seen_at) * 1000)::bigint FROM platform.device WHERE serial = %s", b) == at
