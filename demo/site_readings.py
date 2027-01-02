"""The readings of a site in batches, from its gateway's store (docs/site.md, section 5.5). Each has a name for ever, and counts
once, however often it comes. The answer goes after the commit, and the store deletes what we have only then. A reading that may
not count is kept apart, for a person, and the batch is answered all the same: no single device can stop its site."""

from __future__ import annotations

import datetime as dt
import hashlib
from collections import Counter

import dcbor
from psycopg import Connection

from .contract import Invalid, cbor_as_json, check, read_cbor
from .quiet import over
from .telemetry import TelemetrySink, readings

MOST_BATCH = 16384          # the forwarder's own limit
MOST_READING = 2048         # as for one that comes by itself
CLOCK_S = 60                # how far the gateway's clock may be from ours
KEPT_APART = 1000           # of each gateway. Of older ones, only what they were
NOT_READINGS = ("register", "cfg", "health", "reply", "fw", "check", "maint")      # never a store's: an old one would do harm
WAITS_S, FULL_PCT = 7200, 80    # a reading may wait an hour by our own settings

WHY = {"not_of_the_site": "not of its site then", "held": "held then", "unreadable": "unreadable"}


class SiteReadings:
    def __init__(self, db: Connection, alarm, sink: TelemetrySink, numbers, saw):
        """`numbers(rest, payload)`: a message's numbers by name. `saw(serial, bytes)`: for its traffic (handlers.py)."""
        self.db, self.alarm, self.sink, self.numbers, self.saw = db, alarm, sink, numbers, saw

    def batch(self, gateway: str, site: str | None, payload: bytes, now: dt.datetime) -> bytes:
        """Keeps what is new of it, and returns the answer."""
        if site is None:
            raise Invalid("a batch of readings, from no gateway of a site")
        message = read_cbor(payload, MOST_BATCH)
        check("site/batch", cbor_as_json(message))
        store, refused, new = message["store"], {}, {}
        have = {seq: bytes(digest) for seq, digest in self.db.execute(
            "SELECT seq, digest FROM telemetry.site_reading WHERE gateway = %s AND store = %s AND seq = ANY(%s)",
            (gateway, store, [r[0] for r in message["readings"]]))}
        for seq, topic, at, body, *kind in message["readings"]:
            serial, rest = topic.split("/", 1)
            digest = hashlib.sha256(dcbor.encode([topic, at, body, *kind])).digest()
            if serial == "site" or rest.split("/")[0] in NOT_READINGS:
                refused[seq] = "topic"
            elif len(body) > MOST_READING:
                refused[seq] = "too_large"
            elif seq not in have:
                have[seq] = digest
                new[seq] = (digest, serial, rest, _time(at, now), body)
            elif have[seq] != digest:
                refused[seq] = "conflict"
        self._keep(gateway, site, store, new, now)
        if "conflict" in refused.values():
            self.alarm(self.db, gateway, "store_is_a_copy", "its store has other readings under names that we have already, as a "
                       "copy of a disk would. It is told to take a new name. A few readings may count twice")
        answer = {"v": 1, "store": store, "id": message["id"]}
        if refused:
            answer["refused"] = [{"seq": seq, "why": why} for seq, why in refused.items()]
        check("site/batch-ack", cbor_as_json(answer))
        return dcbor.encode(answer)

    def _keep(self, gateway: str, site: str, store: bytes, new: dict, now: dt.datetime) -> None:
        good, rows, apart, last = [], [], Counter(), {}
        rights = self._rights(site, [(serial, at) for _, serial, _, at, _ in new.values()])
        for (seq, (digest, serial, rest, at, body)), (here, released, until_now) in zip(new.items(), rights, strict=True):
            why = None if serial == gateway else "not_of_the_site" if not here else None if released else "held"
            if why is None:
                try:
                    if rest not in ("telemetry", "event"):
                        raise Invalid("no topic that we can read")
                    good += readings(serial, self.numbers(rest, body), now, at)
                except Exception:       # whatever a hostile reading can raise, the others of its batch count
                    why = "unreadable"
            if why is None:
                last[serial] = max(at, last.get(serial, at))
                self.saw(serial, len(rest) + len(body))     # so a crazy one behind a gateway is named
            else:
                if not until_now:       # else it was on its way when its device was held or moved: no fault of anybody's
                    apart[why, serial] += 1
            what = (f"{serial}/{rest}", at, body) if why else (None, None, None)
            rows.append((gateway, store, seq, digest, now, why, *what))
        with self.db.cursor() as c:
            c.executemany("INSERT INTO telemetry.site_reading "
                          "(gateway, store, seq, digest, received_at, apart, topic, at, payload) "
                          "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)", rows)
            c.executemany("UPDATE platform.device SET seen_at = greatest(seen_at, %s) WHERE serial = %s",
                          [(at, serial) for serial, at in sorted(last.items())])
        self.sink.store(good)
        if apart:
            self._apart(gateway, apart)

    def _rights(self, site: str, asked: list[tuple[str, dt.datetime]]) -> list[tuple[bool, bool, bool]]:
        """Of each device at its time: whether it was of this site, whether it was released there, and whether it had been so
        until a moment before. A little before counts too, as the gateway's clock may be behind ours."""
        return self.db.execute(
            "SELECT coalesce(bool_or(true) FILTER (WHERE t.serial IS NOT NULL), false), coalesce(bool_or(t.released), false), "
            "EXISTS (SELECT 1 FROM platform.device_time b WHERE b.serial::text = x.serial AND b.site = %s "
            "AND b.released AND b.until BETWEEN x.at - make_interval(secs => %s) AND x.at) "
            "FROM unnest(%s::text[], %s::timestamptz[]) WITH ORDINALITY AS x (serial, at, n) "
            "LEFT JOIN platform.device_time t ON t.serial::text = x.serial AND t.site = %s "
            "AND t.since <= x.at + make_interval(secs => %s) AND (t.until IS NULL OR t.until > x.at) "
            "GROUP BY x.n, x.serial, x.at ORDER BY x.n",
            (site, CLOCK_S, [s for s, _ in asked], [at for _, at in asked], site, CLOCK_S)).fetchall()

    def _apart(self, gateway: str, apart: Counter) -> None:
        whose = ", ".join(f"{n} of {serial} ({WHY[why]})" for (why, serial), n in apart.most_common(5))
        self.alarm(self.db, gateway, "readings_apart", f"{apart.total()} readings in a batch don't count, and are kept apart: "
                   f"{whose}" + (", and others" if len(apart) > 5 else ""))
        self.db.execute("UPDATE telemetry.site_reading SET payload = NULL WHERE ctid = ANY(ARRAY(SELECT ctid "
                        "FROM telemetry.site_reading WHERE gateway = %s AND payload IS NOT NULL "
                        "ORDER BY received_at DESC, seq DESC OFFSET %s))", (gateway, KEPT_APART))

    def store(self, gateway: str, new: dict | None, old: dict | None) -> None:
        """What the site says of its store, and said before. Its word, as the rest of the state."""
        if new is None:
            return
        if (waits := new["oldest_s"] > WAITS_S) or new["used_pct"] >= FULL_PCT:
            # Counted once for as long as it lasts, though it is said again and again.
            if self.db.execute("SELECT 1 FROM platform.alarm WHERE serial = %s AND kind = 'store_waits' AND closed_at IS NULL "
                               "AND NOT starts_with(detail, 'Over, ')", (gateway,)).fetchone() is None:
                self.alarm(self.db, gateway, "store_waits", f"its store has {new['waiting']} readings that we don't have, "
                           + (f"the oldest for {new['oldest_s'] // 3600} hours" if waits else f"and is {new['used_pct']} % full")
                           + ". Is its connection slow or often away?")
        else:
            over(self.db, [gateway], "store_waits", "it has sent them")
        before = old if old and old["store"] == new["store"] else None      # a new store counts from 0
        more = {k: n - (before["dropped"][k] if before else 0) for k, n in new["dropped"].items()}
        more["set_aside"] = new["set_aside"] - (before["set_aside"] if before else 0)
        said = {"full": "as it was full", "expired": "as the device had set them an end", "too_large": "as they were too large",
                "set_aside": "set aside there, as we refused them or never answered"}
        if lost := [f"{n} {said[k]}" for k, n in more.items() if n > 0]:
            self.alarm(self.db, gateway, "readings_lost", f"readings of its site won't come: {', '.join(lost)}")


def _time(ms: int | None, now: dt.datetime) -> dt.datetime:
    """The reading's, by the gateway's clock. Unknown, or past ours: when it came."""
    if ms is None or ms > (now.timestamp() + CLOCK_S) * 1000:
        return now
    return dt.datetime.fromtimestamp(ms // 1000, dt.UTC) + dt.timedelta(milliseconds=ms % 1000)
