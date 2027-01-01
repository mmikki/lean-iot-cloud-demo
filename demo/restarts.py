"""Restarts, each counted once, for one device and over the fleet (the client's cloud guide, section 5). A rise means that
something is wrong, though each device came back. All of it is the device's own word: it may be wrong, or a lie."""

from __future__ import annotations

import datetime as dt

from psycopg import Connection

FAULTY = ["watchdog", "fault", "silence"]       # `silence`: it restarted itself, as nobody had answered it for days
OFTEN = 3               # faulty ones of one device in a day
MANY = 10               # more devices than these in a day are one alarm more, about the whole fleet
MOST = 100              # at once, and rows for each device: a hostile one may say any number
FLEET = "*"


def _number(x: object) -> int | None:
    return x if isinstance(x, int) and not isinstance(x, bool) and x >= 0 else None


def _silence(body: dict) -> tuple[int, int] | None:
    """How many in a row it made by itself, and the silence before them."""
    monitor = body.get("app", {}).get("monitor")
    if not isinstance(monitor, dict):
        return None
    restarts, silent_s = _number(monitor.get("restarts")), _number(monitor.get("silent_s"))
    return (restarts, silent_s) if restarts and silent_s is not None else None


def _boot(body: dict) -> tuple[int | None, str]:
    boot = body.get("platform", {}).get("boot", {})
    return boot.get("count"), boot.get("reason", "unknown")


def between(old: dict, new: dict) -> tuple[str, int] | None:
    """Why it started since the registration before, and how often. It says why it started last each time that it comes back,
    so the same again is no start. One that doesn't count its starts can have some that we don't see here."""
    (was, before), (count, reason) = _boot(old), _boot(new)
    if was is not None and count is not None:
        starts = count - was if count >= was else 1
    else:
        starts = int(reason != before)      # while it runs it says the same, also if that is nothing
    last, now = _silence(old), _silence(new)
    if now is not None and now != last:
        alone = now[0] - last[0] if last and now[0] > last[0] else now[0]
        return "silence", max(alone, starts)
    return (reason, starts) if starts else None


class Restarts:
    def __init__(self, db: Connection, alarm):
        self.db, self.alarm = db, alarm

    def registered(self, serial: str, old: dict, new: dict, via: str | None) -> None:
        found = between(old, new)
        if found is not None:
            self.add(serial, *found, _version(new), via)

    def reported(self, serial: str, since: dt.datetime) -> None:
        """Its health report shows a start after the one before, at `since`. Counted only if its registrations couldn't tell."""
        body, via, known = self.db.execute(
            "SELECT r.body, r.via::text, EXISTS (SELECT 1 FROM platform.restart s WHERE s.serial = d.serial AND s.at > %s) "
            "FROM platform.device d JOIN platform.registration r ON r.id = d.registration WHERE d.serial = %s",
            (since, serial)).fetchone() or ({}, None, True)
        count, reason = _boot(body)
        if not known and count is None:
            self.add(serial, reason, 1, _version(body), via)

    def add(self, serial: str, reason: str, n: int, version: str, via: str | None) -> None:
        self.db.execute("INSERT INTO platform.restart (serial, reason, n, version, via) VALUES (%s, %s, %s, %s, %s)",
                        (serial, reason, min(n, MOST), version, via))
        self.db.execute("DELETE FROM platform.restart WHERE serial = %s AND id <= (SELECT id FROM platform.restart "
                        "WHERE serial = %s ORDER BY id DESC OFFSET %s LIMIT 1)", (serial, serial, MOST))
        if reason not in FAULTY:
            return
        times = self.db.execute("SELECT sum(n) FROM platform.restart WHERE serial = %s AND reason = ANY(%s) "
                                "AND at > now() - interval '1 day'", (serial, FAULTY)).fetchone()[0]
        if times >= OFTEN:
            self.alarm(self.db, serial, "restarts", f"it restarted {times} times in a day, and nobody asked for it. The last: "
                       f"{reason}, with version {version or 'unknown'}")
        # A gateway and its site are one: we have only its word for the others.
        devices = self.db.execute("SELECT count(DISTINCT coalesce(via, serial)) FROM platform.restart WHERE reason = ANY(%s) "
                                  "AND at > now() - interval '1 day'", (FAULTY,)).fetchone()[0]
        if devices > MANY:
            worst, those = self.db.execute(
                "SELECT version, count(DISTINCT coalesce(via, serial)) FROM platform.restart WHERE reason = ANY(%s) "
                "AND at > now() - interval '1 day' GROUP BY version ORDER BY 2 DESC, 1 LIMIT 1", (FAULTY,)).fetchone()
            self.alarm(self.db, FLEET, "many_restarts", f"{devices} devices restarted in a day, and nobody asked for it. {those} "
                       f"of them run version {worst or 'unknown'}. Is it that version, or didn't we answer them?")


def _version(body: dict) -> str:
    return str(body.get("app", {}).get("version", ""))[:64]
