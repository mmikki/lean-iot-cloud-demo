"""Unusual traffic: more than a healthy device sends, for a long time or in a day (the client's cloud guide, section 5). The
broker refuses a flood (broker/emqx.conf). This tells a person of what is below that and still too much. An alarm only: what
it is, and whether to hold the device, is for a person."""

from __future__ import annotations

import os
import time
from collections import defaultdict

from psycopg import Connection

from .quiet import over

MINUTE_S = float(os.environ.get("TRAFFIC_MINUTE_S", "60"))      # shorter in the tests only
MESSAGES, BYTES = 5, 16 * 1024      # a second. Half of what the client lets its application send without end
LONG = 10                           # minutes, one after the other: who was away may send at once what it has saved
IN_A_DAY = 50_000_000               # bytes. The day is UTC's
GATEWAY = 5                         # times as much: it speaks for its site's devices

ADD = """
    INSERT INTO platform.traffic AS t (serial, messages, bytes, busy)
    SELECT d.serial, x.n, x.b, (x.n > %(messages)s * m.times OR x.b > %(bytes)s * m.times)::int
    FROM unnest(%(serials)s::text[], %(n)s::bigint[], %(b)s::bigint[]) AS x (serial, n, b)
    JOIN platform.device d ON d.serial = x.serial, LATERAL (SELECT CASE WHEN d.gateway THEN %(gateway)s ELSE 1 END AS times) m
    ON CONFLICT (serial) DO UPDATE SET day = excluded.day,
        messages = excluded.messages + CASE WHEN t.day = excluded.day THEN t.messages ELSE 0 END,
        bytes = excluded.bytes + CASE WHEN t.day = excluded.day THEN t.bytes ELSE 0 END,
        busy = CASE WHEN excluded.busy = 0 THEN 0 ELSE t.busy + 1 END
    RETURNING t.serial::text, new.busy, coalesce(old.busy, 0), new.bytes, CASE WHEN old.day = new.day THEN old.bytes ELSE 0 END,
        (SELECT CASE WHEN d.gateway THEN %(gateway)s ELSE 1 END FROM platform.device d WHERE d.serial = t.serial)"""


class Traffic:
    """Counted here, and written once a minute: a message more costs nothing in the database."""

    def __init__(self, db: Connection, alarm):
        self.db, self.alarm = db, alarm
        self.since = time.monotonic()
        self._begin()

    def _begin(self) -> None:
        self.seen: dict[str, list[int]] = defaultdict(lambda: [0, 0])

    def saw(self, serial: str, size: int, n: int = 1) -> None:
        was = self.seen[serial]
        was[0] += n
        was[1] += size

    def look(self) -> None:
        now = time.monotonic()
        if now - self.since >= MINUTE_S:
            seconds, self.since = now - self.since, now
            self.add_up(seconds)

    def add_up(self, seconds: float) -> None:
        seen = {s: x for s, x in self.seen.items() if x[0] > 0}
        self._begin()
        with self.db.transaction():
            rows = self.db.execute(ADD, {
                "serials": list(seen), "n": [n for n, _ in seen.values()], "b": [b for _, b in seen.values()],
                "messages": MESSAGES * seconds, "bytes": BYTES * seconds, "gateway": GATEWAY}).fetchall()
            calm = [s for s, busy, before, *_ in rows if busy == 0 and before >= LONG]
            calm += [s for s, before in self.db.execute(
                "UPDATE platform.traffic SET busy = 0 WHERE busy > 0 AND serial <> ALL(%s) RETURNING serial::text, old.busy",
                (list(seen),)) if before >= LONG]
            over(self.db, calm, "traffic_rate", "it sends less again")
            for serial, busy, _, today, before, times in rows:
                n, b = seen[serial]
                if busy and busy % LONG == 0:       # again after as long, if it goes on
                    self.alarm(self.db, serial, "traffic_rate",
                               f"for {busy} minutes it has sent more than {MESSAGES * times} messages or "
                               f"{BYTES * times // 1024} KB a second. Now: {n / seconds:.1f} messages and "
                               f"{b / seconds / 1024:.1f} KB a second")
                if before <= IN_A_DAY * times < today:
                    self.alarm(self.db, serial, "traffic_day",
                               f"it has sent more than {IN_A_DAY * times // 1_000_000} MB today (UTC)")
