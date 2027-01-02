"""The store of a site's readings, beside its gateway (docs/site.md, section 4.1). It writes each to disk before the site's broker
may forget it, sends them to the cloud many at a time, and deletes them once the cloud's database has them: the client's
docs/site-contract.md, section 4. FOR DEMONSTRATION ONLY.

It knows nothing of the devices but their topics, and carries no message but readings. When the broker is gone this program ends
and is started again: what it had is on the disk."""

from __future__ import annotations

import heapq
import logging
import os
import queue
import random
import signal
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import NamedTuple

import dcbor
import paho.mqtt.client as mqtt
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties
from paho.mqtt.subscribeoptions import SubscribeOptions
from recon import h

from demo.contract import Invalid, cbor_as_json, check, read_cbor

SOCKET, SETTINGS = "/run/site/mqtt.sock", Path("/site/readings.cbor")
SECRETS, FILE, REPORT = Path("/run/secrets"), Path("/state/store.db"), Path("/say/store.cbor")
MOST_DISK = int(os.environ.get("STORE_MB", "64")) * 1_000_000      # a day of a reading a second has about 20
BATCH, ANSWER = "d2c/site/batch", "c2d/site/batch/ack"
# The forwarder's largest message is 16 KiB with its topic in the cloud, and the largest gateway's name has 64 characters.
MOST_BATCH = 16000
IN_FLIGHT = 4               # of the forwarder's window of 16: the rest is the devices'
AGAIN_S, MOST_AGAIN_S = 30, 900
TRIES = 5                   # unanswered so often while others are answered: something in it breaks the cloud
NEW_S = 2                   # a reading is new until its wait is over by more,
MISSED_S = 3600             # and then just missed until it is an hour old. Then it is history
# How many bytes may be on their way. The link must not fill, or a new reading waits in the modem behind old ones.
WINDOW, LEAST_WINDOW, MOST_WINDOW = 14000, 4000, 56000
QUICK_S = 1                 # an answer within this lets 1,000 more go, and a slower one halves them
ON_ITS_WAY_S = 10           # a batch without an answer for as long is lost, or waits in a broker: it isn't on the link
LEAST_ROOM = 1000           # with less room than this, wait for an answer rather than send a few readings alone
LOOKS_AT = 5000             # old readings at once, to find some to send
GATHER_S = 0.1              # what comes in this time is written at once: a disk wears out by writes
REPORT_S = 5
ROW = 100                   # bytes that a reading takes besides its own
CLOCK_SET = 1_767_225_600   # 2026-01-01: before it, the computer's clock can't be right
NOT_READINGS = ("register", "cfg/state", "health", "reply", "fw/get", "check", "maint")     # one of each, to try a filter with

log = logging.getLogger("store")


# --- Which readings, and how long each may wait: the cloud's domain `readings` ---------------

def match(filter_: str, topic: str) -> bool:
    f, t = filter_.split("/"), topic.split("/")
    if f[-1] == "#":
        f = f[:-1]
        t = t[:len(f)] if len(t) >= len(f) else t
    return len(f) == len(t) and all(a in ("+", b) for a, b in zip(f, t, strict=True))


def wait_of(topics: dict[str, int], topic: str) -> int:
    """In milliseconds. One that no filter has any more waits no longer."""
    return next((ms for f, ms in topics.items() if match(f, topic)), 0)


class Settings(NamedTuple):
    topics: dict[str, tuple[int, int]]      # each filter's wait, and the one while the site is live
    live_until: int | None

    def live(self, now: float) -> bool:
        """It ends by itself. A clock that isn't set can't tell, and then it goes on."""
        return self.live_until is not None and (now < self.live_until or now < CLOCK_SET)

    def waits(self, now: float) -> dict[str, int]:
        return {f: ms[self.live(now)] for f, ms in self.topics.items()}


def settings(content: bytes) -> Settings:
    """Invalid: not for a store, and the last ones go on."""
    body = read_cbor(content, 16384)
    check("recon/domains/readings", body)
    if not body.get("topics"):
        raise Invalid("no topics")
    for f in body["topics"]:
        # The gateway has checked it too. But our own batches must never come back to us, without end.
        for serial in ("x", "site", f.split("/")[0]):
            if any(match(f, f"{serial}/{rest}") for rest in NOT_READINGS) or match(f, "site/batch") or match(f, "site/state"):
                raise Invalid(f"{f} also has messages that are no readings")
    return Settings({f: (t["wait_ms"], t.get("live_ms", t["wait_ms"])) for f, t in body["topics"].items()},
                    body.get("live_until"))


# --- On the disk --------------------------------------------------------------------------------

class Got(NamedTuple):
    """A message from the site's broker. `lasts_s`: the device wants it dropped after that."""
    mid: int
    again: bool
    topic: str              # without d2c/
    payload: bytes
    kind: str | None = None
    lasts_s: int | None = None


TABLES = """
CREATE TABLE IF NOT EXISTS reading (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,  -- never given out again, whatever was deleted
    serial TEXT NOT NULL, event INTEGER NOT NULL, topic TEXT NOT NULL,
    came REAL NOT NULL, at INTEGER,         -- by our clock. `at`: in milliseconds, for the cloud. NULL: the clock wasn't set
    ends REAL, payload BLOB NOT NULL, kind TEXT, bytes INTEGER NOT NULL,
    aside TEXT);                            -- why it isn't sent any more
DROP INDEX IF EXISTS reading_waits;
CREATE INDEX IF NOT EXISTS reading_came ON reading (came) WHERE aside IS NULL;
CREATE INDEX IF NOT EXISTS reading_ends ON reading (ends) WHERE ends IS NOT NULL;
CREATE INDEX IF NOT EXISTS reading_whose ON reading (serial, event, seq);
CREATE TABLE IF NOT EXISTS fact (name TEXT PRIMARY KEY, value) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS taken (mid INTEGER PRIMARY KEY, digest BLOB NOT NULL);
"""


ROW_ = "seq, topic, at, payload, kind, came"


class Disk:
    def __init__(self, file: Path = FILE, most: int = MOST_DISK, clock=time.time):
        self.most, self.clock = most, clock
        try:
            self._open(file)
            if (said := self.db.execute("PRAGMA quick_check(1)").fetchone()[0]) != "ok":
                raise sqlite3.DatabaseError(said)
        except sqlite3.OperationalError:
            raise                       # as when another has it, or the disk is full: nothing is wrong with the file
        except sqlite3.DatabaseError as e:
            log.error("the store is damaged, and what was in it is lost to the cloud: %s. Beginning a new one", e)
            self.db.close()
            file.rename(f"{file}.damaged-{int(time.time())}")
            for more in ("-wal", "-shm"):
                Path(f"{file}{more}").unlink(missing_ok=True)
            self._open(file)
        self.sizes = {(s, e): n for s, e, n in self.db.execute("SELECT serial, event, sum(bytes) FROM reading GROUP BY 1, 2")}

    def _open(self, file: Path) -> None:
        self.db = sqlite3.connect(file, isolation_level=None)
        # FULL: a number that the cloud has seen must not be given out again after a power cut.
        self.db.executescript("PRAGMA journal_mode = WAL; PRAGMA synchronous = FULL;" + TABLES)
        self.facts = dict(self.db.execute("SELECT name, value FROM fact"))
        if "store" not in self.facts:
            self.fact(store=os.urandom(8), batch=0, full=0, expired=0, too_large=0)

    def fact(self, **facts) -> None:
        self.facts |= facts
        self.db.executemany("REPLACE INTO fact VALUES (?, ?)", facts.items())

    # What it adds up to.
    @property
    def name(self) -> bytes:
        return self.facts["store"]

    @property
    def dropped(self) -> dict[str, int]:
        return {k: self.facts[k] for k in ("full", "expired", "too_large")}

    @property
    def used(self) -> int:
        return sum(self.sizes.values())

    @property
    def used_pct(self) -> int:
        return min(100, self.used * 100 // self.most)

    @property
    def waiting(self) -> int:
        return self.db.execute("SELECT count(*) FROM reading WHERE aside IS NULL").fetchone()[0]

    @property
    def aside(self) -> int:
        return self.db.execute("SELECT count(*) FROM reading WHERE aside IS NOT NULL").fetchone()[0]

    def says(self, delay_ms: int | None) -> dict:
        """As the client's schema site/state has it."""
        oldest = self.db.execute("SELECT came FROM reading WHERE aside IS NULL ORDER BY came LIMIT 1").fetchone()
        return {"store": self.name, "waiting": self.waiting, "oldest_s": max(0, int(self.clock() - oldest[0])) if oldest else 0,
                "delay_ms": delay_ms, "used_pct": self.used_pct, "dropped": self.dropped, "set_aside": self.aside}

    # What changes it: each in one transaction.
    def take(self, messages: list[Got]) -> None:
        """Once this returns they are on the disk."""
        now = self.clock()
        at = int(now * 1000) if now > CLOCK_SET else None
        with self.db:
            self.db.execute("BEGIN")
            for m in messages:
                digest = h(dcbor.encode([m.topic, m.payload]))
                # One that we had written when we were stopped, before the broker heard so.
                if m.again and self.db.execute("SELECT 1 FROM taken WHERE mid = ? AND digest = ?", (m.mid, digest)).fetchone():
                    continue
                self.db.execute("REPLACE INTO taken VALUES (?, ?)", (m.mid, digest))
                if len(as_sent(0, m.topic, at, m.payload, m.kind)) > MOST_BATCH - 100:
                    self.fact(too_large=self.facts["too_large"] + 1)
                    continue
                serial, rest = m.topic.split("/", 1)
                event, size = int(rest == "event"), len(m.topic) + len(m.payload) + len(m.kind or "") + ROW
                self.db.execute("INSERT INTO reading (serial, event, topic, came, at, ends, payload, kind, bytes) "
                                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                (serial, event, m.topic, now, at, m.lasts_s and now + m.lasts_s, m.payload, m.kind, size))
                self._size(serial, event, size)
            self._make_room()

    def _size(self, serial: str, event: int, more: int) -> None:
        self.sizes[serial, event] = self.sizes.get((serial, event), 0) + more
        if not self.sizes[serial, event]:
            del self.sizes[serial, event]

    def _make_room(self) -> None:
        """The oldest of whoever takes the most, so that one crazy device doesn't push the others out. Events only when there
        is nothing else."""
        while (over := self.used - self.most) > 0:
            serial, event = max(self.sizes, key=lambda k: (not k[1], self.sizes[k]))
            gone, n = [], 0
            for seq, size in self.db.execute("SELECT seq, bytes FROM reading WHERE serial = ? AND event = ? "
                                             "ORDER BY seq LIMIT 50", (serial, event)):
                if n >= over:
                    break
                gone.append(seq)
                n += size
            self.fact(full=self.facts["full"] + self._delete(gone))

    def _delete(self, seqs) -> int:
        n = 0
        for seq in seqs:
            for serial, event, size in self.db.execute("DELETE FROM reading WHERE seq = ? RETURNING serial, event, bytes",
                                                       (seq,)):
                self._size(serial, event, -size)
                n += 1
        return n

    def expire(self, flying: set[int]) -> None:
        now = self.clock()
        with self.db:
            self.db.execute("BEGIN")
            old = [s for s, in self.db.execute("SELECT seq FROM reading WHERE ends <= ? AND aside IS NULL", (now,))
                   if s not in flying]
            if old:
                self.fact(expired=self.facts["expired"] + self._delete(old))

    def since(self, seq: int, came: float) -> list[tuple]:
        """Those after this one that came at this time or later."""
        return self.db.execute("SELECT seq, topic, came, bytes FROM reading WHERE seq > ? AND aside IS NULL AND came >= ? "
                               "ORDER BY seq", (seq, came)).fetchall()

    def row(self, seq: int) -> tuple | None:
        return self.db.execute(f"SELECT {ROW_} FROM reading WHERE seq = ? AND aside IS NULL", (seq,)).fetchone()

    def oldest(self, since: float):
        """What came at this time or later, and then what came before, each with the oldest first."""
        for which in (">=", "<"):
            yield from self.db.execute(f"SELECT {ROW_} FROM reading WHERE aside IS NULL AND came {which} ? ORDER BY came, seq "
                                       "LIMIT ?", (since, LOOKS_AT)).fetchall()

    def next_batch(self) -> int:
        """Its number: on the disk before it is used, so that no answer is taken for another batch's."""
        self.fact(batch=self.facts["batch"] + 1)
        return self.facts["batch"]

    def done(self, seqs, aside: dict[int, str]) -> None:
        with self.db:
            self.db.execute("BEGIN")
            self._delete(seqs)
            self.db.executemany("UPDATE reading SET aside = ? WHERE seq = ?", [(why, seq) for seq, why in aside.items()])

    def new_name(self) -> None:
        """Its numbers go on. What it has lost was counted under the old name."""
        self.fact(store=os.urandom(8), full=0, expired=0, too_large=0)


# --- To the cloud ---------------------------------------------------------------------------------

def as_sent(seq: int, topic: str, at: int | None, payload: bytes, kind: str | None) -> bytes:
    return dcbor.encode([seq, topic, at, payload] + ([kind] if kind else []))


class Flight:
    def __init__(self, ident: int, rows: list[tuple], body: bytes, old: bool, answered: int, first: float):
        self.ident, self.rows, self.body, self.old = ident, {r[0]: r for r in rows}, body, old
        self.tries, self.sent, self.due, self.mid, self.answered, self.first = 0, 0.0, 0.0, None, answered, first


class Sender:
    """Three queues, and always from the first that has something to send: the new readings, those just missed, and the history
    (the contract, section 4.7). Only the first is in memory, by when each is due, and it can be made again from the disk."""

    def __init__(self, disk: Disk, send, clock=time.time, chance=random.random):
        """`send(body, expires_s)`: returns the message's number."""
        self.disk, self.send, self.clock, self.chance = disk, send, clock, chance
        self.topics: dict[str, int] = {}                # each filter's wait now, in milliseconds
        self.known: dict[str, int] | None = None        # what `new` was made with
        self.new: list[tuple[float, int, int]] = []     # a heap: when it is due, its number, its size
        self.seen = self.size = 0                       # up to which number we have looked, and the size of all in `new`
        self.flights: dict[int, Flight] = {}
        self.answered = 0
        self.window = WINDOW
        self.quickest: dict[int, float] = {}            # answer in each of the last ten minutes
        self.delays: list[tuple[float, int]] = []       # of the new ones: when each was answered, and how long it took

    def step(self) -> None:
        now = self.clock()
        for f in list(self.flights.values()):
            if now >= f.due:
                if f.tries >= TRIES and self.answered > f.answered:
                    self._split(f)
                else:
                    if f.tries:
                        self._slower()
                    self._send(f)
        self.disk.expire(self.flying())
        self._look()
        while len(self.flights) < IN_FLIGHT and (found := self._batch())[0]:
            self._fly(*found)

    def flying(self) -> set[int]:
        return set().union(*(f.rows for f in self.flights.values()))

    def _due(self, topic: str, came: float) -> float:
        return came + wait_of(self.topics, topic) / 1000

    def _is_new(self, now: float, topic: str, came: float) -> bool:
        """Not one from the future, as after the clock was set back: nobody knows how long it has waited."""
        return came <= now + 1 and now <= self._due(topic, came) + NEW_S

    def _look(self) -> None:
        """What has come since, and what isn't new any more."""
        now, most = self.clock(), max(self.topics.values(), default=0) / 1000 + NEW_S
        if self.topics != self.known or (self.new and self.new[0][0] > now + most):
            self.known, self.new, self.seen, self.size = dict(self.topics), [], 0, 0
        flying = None
        for seq, topic, came, size in self.disk.since(self.seen, now - most):
            flying = self.flying() if flying is None else flying
            self.seen = seq
            if seq not in flying and self._is_new(now, topic, came):
                heapq.heappush(self.new, (self._due(topic, came), seq, size - 75))      # in a batch it takes about 25 besides
                self.size += size - 75
        while self.new and self.new[0][0] + NEW_S < now:
            self._pop()

    def _pop(self) -> None:
        self.size -= heapq.heappop(self.new)[2]

    def _batch(self) -> tuple[list[tuple], bool]:
        """What goes next, and whether it is old. Nothing if there is nothing, or too much on its way already."""
        now = self.clock()
        way = [f for f in self.flights.values() if now - f.sent < ON_ITS_WAY_S]
        room = self.window - sum(len(f.body) for f in way)
        if way and room < LEAST_ROOM:
            return [], False
        if self.new and (self.new[0][0] <= now or self.size > min(MOST_BATCH, self.window)):
            if rows := self._new(room):
                return rows, False
        room = min(room, self.window // 2 - sum(len(f.body) for f in way if f.old))
        if (way and room < LEAST_ROOM) or sum(f.old for f in self.flights.values()) >= IN_FLIGHT - 1:
            return [], True
        flying = self.flying()
        return _filled((row for row in self.disk.oldest(now - MISSED_S)
                        if row[0] not in flying and not self._is_new(now, row[1], row[5])), room), True

    def _new(self, room: int) -> list[tuple]:
        """The one that is due first, and as many more as there is room for."""
        def each():
            while self.new:
                row = self.disk.row(self.new[0][1])
                if row:
                    yield row
                self._pop()             # only once it was taken, or is gone from the disk
        return _filled(each(), room)

    def _fly(self, rows: list[tuple], old: bool) -> None:
        ident = self.disk.next_batch()
        body = dcbor.encode({"v": 1, "store": self.disk.name, "id": ident,
                             "readings": [[*r[:4]] + ([r[4]] if r[4] else []) for r in rows]})
        f = self.flights[ident] = Flight(ident, rows, body, old, self.answered, self.clock())
        self._send(f)

    def _send(self, f: Flight) -> None:
        """Each copy lasts until the next one, so one waits during an outage and not many. Some chance, so that a thousand sites
        don't come back in step."""
        wait = min(AGAIN_S * 2 ** f.tries, MOST_AGAIN_S) * (1 + self.chance() / 4)
        f.sent = self.clock()
        f.tries, f.due = f.tries + 1, f.sent + wait
        f.mid = self.send(f.body, max(1, int(wait)))

    def _split(self, f: Flight) -> None:
        """Others are answered, and this one never: a reading in it may break the cloud's program. So it is found."""
        del self.flights[f.ident]
        rows = list(f.rows.values())
        if len(rows) == 1:
            log.error("the cloud never answers reading %d, %s: set aside", rows[0][0], rows[0][1])
            self.disk.done([], {rows[0][0]: "unanswered"})
        else:
            half = len(rows) // 2
            self._fly(rows[:half], f.old)
            self._fly(rows[half:], f.old)

    def _slower(self) -> None:
        self.window = max(LEAST_WINDOW, self.window // 2)

    def _took(self, f: Flight) -> None:
        """Nobody can tell us how fast the link is today. So its answers do. One to a second copy may be the first one's."""
        took = self.clock() - f.sent
        if f.tries != 1 or took < 0:
            return
        # Of ten minutes, as the way may be another one by now. Not of fewer, or a link that is full would become the measure.
        minute = int(self.clock() // 60)
        self.quickest = {m: s for m, s in self.quickest.items() if minute - 10 <= m <= minute}
        self.quickest[minute] = min(took, self.quickest.get(minute, took))
        if took <= max(QUICK_S, 2 * min(self.quickest.values())):
            self.window = min(MOST_WINDOW, self.window + 1000)
        else:
            self._slower()

    def nobody(self, mid: int) -> None:
        """The site's broker had nobody to give it to: the forwarder is away, or has no rule for it."""
        for f in self.flights.values():
            if f.mid == mid:
                f.tries, f.due, f.mid = f.tries - 1, self.clock() + 1, None

    def answer(self, payload: bytes) -> None:
        try:
            a = read_cbor(payload, 16384)
            check("site/batch-ack", cbor_as_json(a))
        except Invalid as e:
            log.warning("no answer that we know: %s", e)
            return
        f = self.flights.get(a["id"])
        if a["store"] != self.disk.name or f is None:
            return                      # to another store, or answered already
        del self.flights[f.ident]
        self.answered += 1
        self._took(f)
        refused = {r["seq"]: r["why"] for r in a.get("refused", []) if r["seq"] in f.rows}
        copy = "conflict" in refused.values()
        now, good = self.clock(), [s for s in f.rows if s not in refused]
        self.disk.done(good, {s: why for s, why in refused.items() if why != "conflict"})
        self.delays += [(now, int((now - came) * 1000)) for _, topic, _, _, _, came in (f.rows[s] for s in good)
                        if f.first <= came + wait_of(self.topics, topic) / 1000 + NEW_S]
        for s, why in refused.items():
            log.warning("the cloud refuses reading %d, %s: %s", s, f.rows[s][1], why)
        if copy:
            log.error("the cloud has other readings by these names: this store is a copy. It takes a new name")
            self.disk.new_name()
            self.flights.clear()
            self.known = None           # what was on its way waits again

    def delay_ms(self) -> int | None:
        self.delays = [d for d in self.delays if d[0] > self.clock() - 60]
        return max((ms for _, ms in self.delays), default=None)


def _filled(rows, room: int) -> list[tuple]:
    """As many as there is room for in one batch. At least one, as a large reading must go too."""
    out, size = [], 100
    for row in rows:
        size += len(as_sent(*row[:5]))
        if out and size > min(room, MOST_BATCH):
            break
        out.append(row)
    return out


# --- The site's broker -----------------------------------------------------------------------------

class Broker:
    """Keeps a session for a day, so that the broker holds what comes while this program starts again. A message is
    acknowledged only when it is on the disk. Everything that comes is handed over by `came`, to one thread."""

    def __init__(self, name: str, password: str):
        self.came: queue.Queue[tuple] = queue.Queue()
        self.lost = threading.Event()
        c = self.mqtt = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, name, protocol=mqtt.MQTTv5, transport="unix",
                                     manual_ack=True)
        c.username_pw_set(name, password)
        c.on_connect = lambda _c, _u, _f, reason, _p: self.lost.set() if reason.is_failure else self.came.put(("open",))
        c.on_disconnect = lambda *_: self.lost.set()
        c.on_subscribe = lambda _c, _u, mid, reasons, _p: self.came.put(("granted", mid, not any(r.is_failure for r in reasons)))
        c.on_publish = lambda _c, _u, mid, reason, _p: self.came.put(("nobody", mid)) if reason.value else None
        c.on_message = self._message

    def _message(self, _client, _userdata, m) -> None:
        if m.topic == ANSWER:
            self.came.put(("answer", m.mid, m.qos, m.payload))
        else:
            p = m.properties
            self.came.put(("reading", m.qos, Got(m.mid, m.dup, m.topic.removeprefix("d2c/"), m.payload,
                                                 getattr(p, "ContentType", None), getattr(p, "MessageExpiryInterval", None))))

    def open(self) -> None:
        p = Properties(PacketTypes.CONNECT)
        p.SessionExpiryInterval, p.ReceiveMaximum = 86400, 200
        self.mqtt.connect(SOCKET, 1, clean_start=False, properties=p)
        self.mqtt.loop_start()

    def send(self, body: bytes, expires_s: int) -> int:
        p = Properties(PacketTypes.PUBLISH)
        p.MessageExpiryInterval = expires_s
        return self.mqtt.publish(BATCH, body, 1, properties=p).mid


class Store:
    def __init__(self, broker: Broker, disk: Disk, file: Path = SETTINGS, report: Path = REPORT):
        self.broker, self.disk, self.file, self.report = broker, disk, file, report
        self.sender = Sender(disk, broker.send)
        self.read = self.uses = None        # which file it was. The hash of the settings that the broker has granted
        self.asked: tuple[int, bytes] | None = None
        self.settings, self.live = Settings({}, None), False
        self.due, self.said = 0.0, None

    def look(self) -> None:
        """New settings, if there are any. An empty file or a wrong one changes nothing."""
        try:
            with open(self.file, "rb") as f:
                s = os.fstat(f.fileno())
                if (s.st_ino, s.st_mtime_ns) == self.read:
                    return
                self.read, content = (s.st_ino, s.st_mtime_ns), f.read(16385)
            new = settings(content)
        except FileNotFoundError:
            return
        except ValueError as e:
            log.error("these settings can't be used, and the last ones go on: %s", e)
            return
        # The broker remembers what we had before this start, so the disk does too. First more, and then less.
        topics = new.topics
        had = [t for t in (self.disk.facts.get("topics") or "").split("\n") if t]
        self.disk.fact(topics="\n".join(sorted({*had, *topics})))
        _, mid = self.broker.mqtt.subscribe([(f"d2c/{t}", SubscribeOptions(1)) for t in sorted(topics)])
        self.asked, self.settings = (mid, h(content)), new
        if gone := sorted({*had} - topics.keys()):
            self.broker.mqtt.unsubscribe([f"d2c/{t}" for t in gone])
            self.disk.fact(topics="\n".join(sorted(topics)))
        log.info("the settings %s: %s", h(content).hex(), new)

    def send(self) -> None:
        now = self.disk.clock()
        if (live := self.settings.live(now)) != self.live:
            self.live = live
            log.info("live: somebody is looking" if live else "no longer live")
        self.sender.topics = self.settings.waits(now)
        self.sender.step()

    def take(self) -> None:
        """What has come from the broker. Waits a moment for it."""
        try:
            came = [self.broker.came.get(timeout=GATHER_S)]
        except queue.Empty:
            return
        time.sleep(GATHER_S / 2)
        while len(came) < 1000 and not self.broker.came.empty():
            came.append(self.broker.came.get())
        if readings := [x for x in came if x[0] == "reading"]:
            self.disk.take([got for _, _, got in readings])
            for _, qos, got in readings:
                self.broker.mqtt.ack(got.mid, qos)
        for what, *more in came:
            if what == "answer":
                mid, qos, payload = more
                self.sender.answer(payload)
                self.broker.mqtt.ack(mid, qos)
            elif what == "nobody":
                self.sender.nobody(*more)
            elif what == "granted" and self.asked and more[0] == self.asked[0]:
                if more[1]:
                    self.uses = self.asked[1]
                else:
                    log.error("the site's broker doesn't let this program have these topics")

    def tell(self) -> None:
        """For the site's program, which tells the cloud. Every few seconds: it takes an old one for a store that stands still."""
        now = time.monotonic()
        said = (self.uses, self.disk.name, self.disk.facts["full"], self.disk.facts["too_large"])
        if now < self.due and said == self.said:
            return
        self.due, self.said = now + REPORT_S, said
        new = self.report.with_suffix(".new")
        new.write_bytes(dcbor.encode({"readings": self.uses, "store": self.disk.says(self.sender.delay_ms())}))
        new.replace(self.report)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s", stream=sys.stdout)
    stopping = threading.Event()
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *_: stopping.set())
    REPORT.unlink(missing_ok=True)
    disk = Disk()
    log.info("store %s: %d readings wait, %d %% full", disk.name.hex(), disk.waiting, disk.used_pct)
    broker = Broker(*((SECRETS / f).read_text() for f in ("name", "password")))
    while not stopping.is_set():
        try:
            broker.open()
            break
        except OSError as e:
            log.info("the broker isn't there yet: %s", e)
            stopping.wait(1)
    while not stopping.is_set():
        if broker.lost.is_set():
            raise SystemExit("the broker is gone: starting anew")
        try:
            if broker.came.get(timeout=1)[0] == "open":
                break
        except queue.Empty:
            pass
    broker.mqtt.subscribe(ANSWER, 1)
    store = Store(broker, disk)
    while not stopping.is_set():
        store.look()
        store.take()
        store.send()
        store.tell()
        if broker.lost.is_set():
            raise SystemExit("the broker is gone: starting anew")
    broker.mqtt.disconnect()
    broker.mqtt.loop_stop()


if __name__ == "__main__":
    main()
