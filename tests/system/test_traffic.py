"""Unusual traffic: more than a healthy device sends, and sent before it has registered (the client's cloud guide, section 5).
Alarms only: a person decides whether to hold the device."""

import json
import time

import psycopg
import pytest
from conftest import MADE, signed, until
from model_device import ModelDevice

from demo.handlers import Handlers
from demo.telemetry import PostgresSink

MINUTE = 60


@pytest.fixture
def alone():
    """The handlers, in a transaction that is never committed: the real worker sees nothing of it. Each test touches only its own
    devices' rows, and is short: the worker would wait for any other, and every device with it."""
    with psycopg.connect(host="db", dbname="demo", user="postgres", password=MADE["passwords"]["admin"]) as db:
        yield Handlers(db, PostgresSink(db))
        db.rollback()


def add(h, serial, site=None, gateway=False):
    if site:
        h.db.execute("INSERT INTO platform.site VALUES (%s) ON CONFLICT DO NOTHING", (site,))
    h.db.execute("INSERT INTO platform.device (serial, expected, access, site, gateway) VALUES (%s, true, 'released', %s, %s)",
                 (serial, site, gateway))


def minutes(h, n, *each, topic="telemetry", payload=b'{"temp_mc": 1}'):
    """`n` minutes, in each of which these devices send so many messages: (serial, how many)."""
    for _ in range(n):
        for serial, many in each:
            for _ in range(many):
                h.traffic.saw(serial, len(topic) + len(payload))
        h.traffic.add_up(MINUTE)


def alarms(h, serial):
    return dict(h.db.execute("SELECT kind, detail FROM platform.alarm WHERE serial = %s AND closed_at IS NULL",
                             (serial,)).fetchall())


def count(h, serial, kind):
    return h.db.execute("SELECT count FROM platform.alarm WHERE serial = %s AND kind = %s", (serial, kind)).fetchone()[0]


def test_too_many_for_ten_minutes(alone):
    add(alone, "T-RATE")
    add(alone, "T-CALM")
    each = ("T-RATE", 301), ("T-CALM", 300)
    minutes(alone, 9, *each)
    assert not alarms(alone, "T-RATE")
    minutes(alone, 1, *each)
    assert "10 minutes" in alarms(alone, "T-RATE")["traffic_rate"] and not alarms(alone, "T-CALM")
    minutes(alone, 9, *each)
    assert count(alone, "T-RATE", "traffic_rate") == 1      # the same one
    minutes(alone, 1, *each)
    assert count(alone, "T-RATE", "traffic_rate") == 2      # and it still goes on


def test_a_burst_is_no_alarm_and_a_calm_minute_begins_anew(alone):
    """A device that was away sends at once what it has saved."""
    add(alone, "T-BURST")
    minutes(alone, 9, ("T-BURST", 600))
    minutes(alone, 1, ("T-BURST", 10))
    minutes(alone, 9, ("T-BURST", 600))
    minutes(alone, 1)               # nothing at all is calm too
    minutes(alone, 9, ("T-BURST", 600))
    assert not alarms(alone, "T-BURST")


def test_few_and_large_ones(alone):
    add(alone, "T-LARGE")
    minutes(alone, 10, ("T-LARGE", 10), payload=b"x" * 100_000)
    assert "KB a second" in alarms(alone, "T-LARGE")["traffic_rate"]


def test_it_is_over_and_comes_back(alone):
    add(alone, "T-OVER")
    minutes(alone, 10, ("T-OVER", 400))
    minutes(alone, 1)
    assert alarms(alone, "T-OVER")["traffic_rate"].startswith("Over, ")
    minutes(alone, 10, ("T-OVER", 400))
    assert not alarms(alone, "T-OVER")["traffic_rate"].startswith("Over, ")


def test_too_much_in_a_day(alone):
    """Too slow for the other alarm, and still more than a device has to say."""
    add(alone, "T-DAY")
    big = b"x" * 1_000_000
    minutes(alone, 1, ("T-DAY", 49), payload=big)
    assert not alarms(alone, "T-DAY")
    minutes(alone, 1, ("T-DAY", 2), payload=big)
    assert "MB" in alarms(alone, "T-DAY")["traffic_day"]
    minutes(alone, 3, ("T-DAY", 2), payload=big)
    assert count(alone, "T-DAY", "traffic_day") == 1        # once in a day
    alone.db.execute("UPDATE platform.traffic SET day = day - 1 WHERE serial = 'T-DAY'")
    minutes(alone, 1, ("T-DAY", 49), payload=big)
    assert count(alone, "T-DAY", "traffic_day") == 1        # a new day
    minutes(alone, 1, ("T-DAY", 2), payload=big)
    assert count(alone, "T-DAY", "traffic_day") == 2


def test_what_a_gateway_sends_counts_for_the_device_too(alone):
    """A gateway speaks for many, so it may send 5 times as much. One crazy device behind it is named."""
    add(alone, "T-GW-CALM", "t-traffic", gateway=True)
    add(alone, "T-GW-WILD", "t-traffic-2", gateway=True)
    add(alone, "T-BEHIND", "t-traffic")
    for _ in range(10):
        alone.message("d2c/T-GW-CALM/fwd/T-BEHIND/telemetry", b'{"temp_mc": 1}')
        # As if it were 310 messages in a minute, and not one.
        minutes(alone, 1, ("T-GW-CALM", 309), ("T-BEHIND", 309), ("T-GW-WILD", 1501))
    assert "traffic_rate" in alarms(alone, "T-BEHIND") and "traffic_rate" in alarms(alone, "T-GW-WILD")
    assert "traffic_rate" not in alarms(alone, "T-GW-CALM")


def test_an_updates_questions_dont_count(alone, monkeypatch):
    """Some hundreds, one after the other. Without an order they get no answer, and count."""
    add(alone, "T-PIECES")
    given = [None]
    monkeypatch.setattr("demo.handlers.piece", lambda *_: given[0])
    for answer, n in (("c2d/T-PIECES/fw/1.1.0/A/0", b"x"), 0), (None, 20):
        given[0] = answer
        for _ in range(20):
            alone.message("d2c/T-PIECES/fw/get", b"{}")
        alone.traffic.add_up(MINUTE)
        assert (alone.db.execute("SELECT sum(messages) FROM platform.traffic WHERE serial = 'T-PIECES'").fetchone()[0] or 0) == n


def test_invalid_ones_count_and_the_unknown_cost_nothing(alone):
    add(alone, "T-GARBAGE")
    for _ in range(5):
        alone.message("d2c/T-GARBAGE/telemetry", b"garbage")
    alone.traffic.saw("T-NO-SUCH-DEVICE", 5)
    alone.traffic.add_up(MINUTE)
    assert alone.db.execute("SELECT serial::text, messages FROM platform.traffic WHERE serial IN ('T-GARBAGE', "
                            "'T-NO-SUCH-DEVICE')").fetchall() == [("T-GARBAGE", 5)]


def test_it_is_remembered_when_the_worker_starts_anew(alone):
    add(alone, "T-AGAIN")
    minutes(alone, 6, ("T-AGAIN", 400))
    other = Handlers(alone.db, None)
    minutes(other, 4, ("T-AGAIN", 400))
    assert "traffic_rate" in alarms(alone, "T-AGAIN")


def test_a_real_flood_through_the_broker(cloud, device):
    """Here a minute is a second (test.sh). The flood goes on all the time, and nobody holds the device."""
    d = device("T-FLOOD")
    cloud.released(d.serial)
    until(lambda: d.answer == "stored")
    end = time.monotonic() + 40
    while "traffic_rate" not in cloud.alarms(d.serial):
        assert time.monotonic() < end, "no alarm"
        for _ in range(20):
            d.publish("telemetry", {"temp_mc": 1})
        time.sleep(0.5)
    assert cloud.one("SELECT access::text FROM platform.device WHERE serial = %s", d.serial) == "released"
    until(lambda: cloud.alarms(d.serial)["traffic_rate"]["detail"].startswith("Over, "))


def connects(h, serial, seconds_ago):
    h.presence(serial, True)
    h.db.execute("UPDATE platform.device SET connected_at = now() - make_interval(secs => %s) WHERE serial = %s",
                 (seconds_ago, serial))


def speaks(h, serial, rest="telemetry", payload=b'{"temp_mc": 1}'):
    h.message(f"d2c/{serial}/{rest}", payload)
    return "unregistered" in alarms(h, serial)


def registers(h, serial):
    d = ModelDevice(serial, signed(serial))     # never connected
    assert h.message(f"d2c/{serial}/register", json.dumps(d.registration(d.core.limits.announce())).encode())


def test_one_that_speaks_before_it_has_registered(alone):
    add(alone, "T-RUDE")
    assert not speaks(alone, "T-RUDE")          # we don't know when it connected
    connects(alone, "T-RUDE", 5)
    assert not speaks(alone, "T-RUDE")          # it may be a message from before, or an old client's
    connects(alone, "T-RUDE", 61)
    assert not speaks(alone, "T-RUDE", "health", b"{}")     # it may say how it is, and register
    assert speaks(alone, "T-RUDE")
    assert "telemetry" in alarms(alone, "T-RUDE")["unregistered"]


def test_one_that_registers_may_speak(alone):
    add(alone, "T-POLITE")
    connects(alone, "T-POLITE", 300)
    registers(alone, "T-POLITE")
    assert not speaks(alone, "T-POLITE") and not speaks(alone, "T-POLITE", "check", b'{"id": "1"}')
    # A new connection begins again as not registered.
    alone.db.execute("UPDATE platform.device SET registered_at = now() - interval '200 seconds' WHERE serial = 'T-POLITE'")
    connects(alone, "T-POLITE", 100)
    assert speaks(alone, "T-POLITE", "check", b'{"id": "2"}')


def test_a_gateway_registers_before_it_speaks_for_others(alone):
    add(alone, "T-GW-RUDE", "t-rude", gateway=True)
    add(alone, "T-BEHIND-RUDE", "t-rude")
    connects(alone, "T-GW-RUDE", 61)
    alone.message("d2c/T-GW-RUDE/fwd/T-BEHIND-RUDE/telemetry", b'{"temp_mc": 1}')
    # It is the gateway's fault: of the device's own connection we know nothing.
    assert "unregistered" in alarms(alone, "T-GW-RUDE") and "unregistered" not in alarms(alone, "T-BEHIND-RUDE")
