"""Held and shut out without a person: only for what a healthy device never does (ACC-11)."""

import datetime as dt
import json
from types import SimpleNamespace

import psycopg
import pytest
from conftest import MADE, until

from demo import watch
from demo.batches import SUSPECT
from demo.broker import BrokerAway
from demo.handlers import Handlers
from demo.requests import Requests
from demo.worker import REFUSED, Worker

BANNED = 0x8A


def access(cloud, d):
    return cloud.one("SELECT access::text FROM platform.device WHERE serial = %s", d.serial)


def acts(cloud, d):
    return [a for a, in cloud.db.execute("SELECT action FROM platform.audit WHERE serial = %s AND actor = 'worker' "
                                         "AND action LIKE '%%by_itself' ORDER BY id", (d.serial,))]


def released(cloud, device, serial):
    d = device(serial)
    cloud.released(serial)
    until(lambda: d.answer == "stored")
    return d


def later(cloud, d):
    """As if its hold were from two minutes ago."""
    cloud.db.execute("UPDATE platform.audit SET at = at - interval '2 minutes' WHERE serial = %s", (d.serial,))


def test_one_that_speaks_as_another_is_held_and_then_shut_out(cloud, device):
    d = released(cloud, device, "T-WATCH-1")
    d.mqtt.publish("d2c/DEMO-0001/telemetry", b'{"temp_mc": 1}', 1)
    d.ends.get(timeout=5)
    until(lambda: d.answer == "hold")
    assert access(cloud, d) == "limited" and acts(cloud, d) == ["held_by_itself"]
    assert cloud.alarms(d.serial)["refused_publish"]["detail"].endswith("d2c/DEMO-0001/telemetry. It is held")
    # What was on its way doesn't count.
    d.mqtt.publish("d2c/DEMO-0001/telemetry", b'{"temp_mc": 2}', 1)
    until(lambda: cloud.alarms(d.serial)["refused_publish"]["count"] == 2)
    assert access(cloud, d) == "limited"
    later(cloud, d)
    d.mqtt.publish("d2c/DEMO-0001/telemetry", b'{"temp_mc": 3}', 1)
    until(lambda: BANNED in list(d.connections.queue), timeout=15)
    assert acts(cloud, d) == ["held_by_itself", "shut_out_by_itself"]
    # A person lets it in again, and releases it. It isn't a suspect any more.
    assert cloud.change(d.serial, "unblock") == ("done", None)
    assert cloud.change(d.serial, "release") == ("done", None)


@pytest.mark.parametrize("topic", ["c2d/DEMO-0001/#", "d2c/#", "#", "$SYS/#", "demo/refused"])
def test_one_that_listens_as_another_is_held(cloud, device, topic):
    d = released(cloud, device, f"T-WATCH-L{len(topic)}")
    d.mqtt.subscribe(topic)
    until(lambda: access(cloud, d) == "limited")
    assert cloud.alarms(d.serial)["refused_subscribe"]["detail"] == f"it tried to listen to {topic}. It is held"


def test_one_that_registers_as_another_is_held_and_no_more(cloud, device):
    d = released(cloud, device, "T-WATCH-2")
    d.publish("register", d.registration(d.core.limits.announce(), serial="DEMO-0001"))
    until(lambda: acts(cloud, d) == ["held_by_itself"] and d.answer == "hold")
    later(cloud, d)
    d.publish("register", d.registration(d.core.limits.announce(), serial="DEMO-0001"))
    until(lambda: cloud.alarms(d.serial)["serial_mismatch"]["count"] == 2)
    assert acts(cloud, d) == ["held_by_itself"] and access(cloud, d) == "limited"


def test_its_own_topics_are_only_an_alarm(cloud, device):
    d = device("T-WATCH-3")
    d.publish("telemetry", {"temp_mc": 1})
    until(lambda: "refused_publish" in cloud.alarms(d.serial))
    assert acts(cloud, d) == [] and d.ends.empty()


def test_a_batch_doesnt_release_a_suspect(cloud, device):
    bad, good = released(cloud, device, "T-WATCH-4"), device("T-WATCH-5")
    bad.mqtt.publish("d2c/DEMO-0001/telemetry", b"{}", 1)
    until(lambda: access(cloud, bad) == "limited")
    status, b = cloud.releaser("POST", "/batches", {"action": "release", "reason": "all", "devices": [bad.serial, good.serial]})
    assert status == 202
    b = until(lambda: (b2 := next(x for x in cloud.operator("GET", "/batches")[1] if x["id"] == b["id"]))["finished_at"] and b2)
    assert [(d["state"], d["result"]) for d in b["devices"]] == [("skipped", SUSPECT), ("done", None)]
    assert (access(cloud, bad), access(cloud, good)) == ("limited", "released")
    # Alone, with a reason, it is released.
    until(lambda: bad.answer == "hold")
    cloud.released(bad.serial)
    until(lambda: bad.answer == "stored")


class Broker:
    def __init__(self):
        self.away, self.done = True, []

    def end_session(self, serial):
        if self.away:
            raise BrokerAway("no answer")
        self.done.append(serial)


@pytest.fixture
def alone():
    """The handlers, in a transaction that is never committed: the real worker sees nothing of it."""
    with psycopg.connect(host="db", dbname="demo", user="postgres", password=MADE["passwords"]["admin"]) as db:
        db.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ      # nor do we see whom it holds meanwhile
        db.execute("DELETE FROM platform.audit WHERE action LIKE '%by_itself'")
        yield Handlers(db, None)
        db.rollback()


def tries(h, serial, topic="d2c/DEMO-0001/telemetry"):
    h.db.execute("INSERT INTO platform.device (serial, expected, access, access_asked) "
                 "VALUES (%s, true, 'released', now() - interval '1 day') ON CONFLICT DO NOTHING", (serial,))
    h.refused(serial, "publish", topic)
    return h.db.execute("SELECT access::text FROM platform.device WHERE serial = %s", (serial,)).fetchone()[0]


def test_the_back_end_isnt_the_device_of_its_name():
    """While the database is away, the broker refuses the back end too."""
    seen = []
    worker = SimpleNamespace(mqtt=SimpleNamespace(ack=lambda *_: None))
    for client in "b:worker", "d:worker":
        said = {"clientid": client, "username": "worker", "action": "subscribe", "topic": client}
        Worker.handle(worker, SimpleNamespace(refused=lambda *a: seen.append(a)),
                      SimpleNamespace(topic=REFUSED, payload=json.dumps(said).encode(), mid=1, qos=0))
    assert seen == [("worker", "subscribe", "d:worker")]


def test_no_more_than_so_many_in_an_hour(alone, monkeypatch):
    monkeypatch.setattr(watch, "MOST", 3)
    assert [tries(alone, f"T-BRAKE-{n}") for n in range(5)] == ["limited"] * 3 + ["released"] * 2
    detail = alone.db.execute("SELECT detail FROM platform.alarm WHERE serial = '*' AND kind = 'many_suspects'").fetchone()[0]
    assert detail.startswith("3 devices were held or shut out within an hour")
    # One of the three may still be shut out, and an hour later it goes on.
    alone.db.execute("UPDATE platform.audit SET at = at - interval '2 minutes' WHERE serial = 'T-BRAKE-0'")
    assert tries(alone, "T-BRAKE-0") == "blocked"
    alone.db.execute("UPDATE platform.audit SET at = at - interval '1 hour' WHERE action LIKE '%by_itself'")
    assert tries(alone, "T-BRAKE-4") == "limited"


def test_it_can_be_turned_off(alone, monkeypatch):
    monkeypatch.setattr(watch, "ACTS", False)
    assert tries(alone, "T-OFF-1") == "released"
    assert alone.db.execute("SELECT detail FROM platform.alarm WHERE serial = 'T-OFF-1'").fetchone()[0].endswith("telemetry")


def test_a_persons_release_begins_anew(alone):
    """Held by a person after it, it isn't shut out for its next attempt: that is its first."""
    requests = Requests(alone.db, alone, SimpleNamespace(end_session=lambda serial: None))
    assert tries(alone, "T-ANEW-1") == "limited" and alone.watch.suspect("T-ANEW-1")
    for n, (kind, who) in enumerate([("release", "releaser"), ("hold", "operator")], 1):
        asked = alone.db.execute("SELECT now() + make_interval(secs => %s)", (n,)).fetchone()[0]
        assert requests.carry_out(kind, "T-ANEW-1", {"reason": "x"}, who, asked)[1] == "done"
        assert not alone.watch.suspect("T-ANEW-1")
    alone.db.execute("UPDATE platform.audit SET at = at - interval '2 minutes' WHERE serial = 'T-ANEW-1'")
    assert tries(alone, "T-ANEW-1") == "limited" and alone.watch.suspect("T-ANEW-1") == "held_by_itself"


def test_the_last_word_goes_before_the_connection_ends(alone):
    broker = Broker()
    broker.away = False
    tries(alone, "T-WORD-1")
    assert Requests(alone.db, alone, broker).end_the_suspects() and broker.done == [] and len(alone.watch.to_end) == 1


def test_the_newest_word_wins_and_the_connection_ends_later(alone, monkeypatch):
    monkeypatch.setattr(watch, "LAST_WORD_S", 0)
    broker = Broker()
    requests = Requests(alone.db, alone, broker)
    asked = alone.db.execute("SELECT now()").fetchone()[0] - dt.timedelta(seconds=1)
    assert tries(alone, "T-LATE-1") == "limited"
    # A release that was asked for before the hold doesn't undo it.
    assert requests.carry_out("release", "T-LATE-1", {"reason": "x"}, "releaser", asked)[1] == "failed"
    assert not requests.end_the_suspects() and [w[1:] for w in alone.watch.to_end] == [("hold", "T-LATE-1")]
    broker.away = False
    assert requests.end_the_suspects() and broker.done == ["T-LATE-1"] and alone.watch.to_end == []
