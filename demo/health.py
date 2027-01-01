"""How a device says it is: the health report (docs/health.md). It is checked,
stored and compared with the one before. No report changes what a device
may do: it may be wrong, or a lie."""

from __future__ import annotations

import datetime as dt

import dcbor
from psycopg import Connection
from psycopg.types.json import Jsonb

from .contract import check_known, read_json
from .fleet import LIFTED_AT

MOST_BYTES = 2048       # the client's own limit is 1,200
KEEP_REPORTS = 1000     # for each device: a number, as a hostile one may send any number
STANDS_STILL = 3        # units of work expected, and none done
USUAL_S = 3600          # the client's own interval, where nobody told us another
GRACE_S = 300           # beyond two intervals: a keep-alive

Report = tuple[dt.datetime, dict]       # when we got it, and what it says


def since(old: Report | None, new: Report) -> dict:
    """What happened between two reports. The counters run from the device's
    start: after a restart they are compared with 0, as is the first report."""
    at, body = new
    restarted = False
    base = {"expected": 0, "done": 0}
    if old is not None:
        between, ran = (at - old[0]).total_seconds(), old[1]["uptime_s"]
        was, now = old[1].get("app"), body.get("app")
        # Had it gone on, it would have run for `ran + between` now. After a
        # restart it is `between` at most. Halfway leaves room for a slow
        # network and an inexact clock.
        restarted = body["uptime_s"] < max(ran, between + ran / 2) \
            or bool(was and now and any(now[k] < was[k] for k in base))
        if was and not restarted:
            base = was
    work = {k: body["app"][k] - base[k] for k in base} if "app" in body else None
    return {"restarted": restarted, "work": work}


def going_on(body: dict) -> list[str]:
    return [p["code"] for p in body["problems"] if "ended_s" not in p]


class Health:
    def __init__(self, db: Connection, alarm, device, restarted):
        """`device(serial)`: its configuration's record and the contents. `restarted(serial, since)` is told of a restart."""
        self.db, self.alarm, self.device, self.restarted = db, alarm, device, restarted

    def report(self, serial: str, payload: bytes, at: dt.datetime) -> None:
        body = read_json(payload, MOST_BYTES)
        check_known("health", body)
        old = self.db.execute("SELECT received_at, body FROM telemetry.health_report WHERE serial = %s "
                              "ORDER BY id DESC LIMIT 1", (serial,)).fetchone()
        self.db.execute("INSERT INTO telemetry.health_report (serial, received_at, body) VALUES (%s, %s, %s)",
                        (serial, at, Jsonb(body)))
        self.db.execute("DELETE FROM telemetry.health_report WHERE serial = %s AND id <= (SELECT id FROM "
                        "telemetry.health_report WHERE serial = %s ORDER BY id DESC OFFSET %s LIMIT 1)",
                        (serial, serial, KEEP_REPORTS))
        was = self.db.execute("SELECT health FROM platform.device WHERE serial = %s", (serial,)).fetchone()[0]
        between, problems = since(old, (at, body)), going_on(body)
        work = between["work"]
        if between["restarted"]:
            self.restarted(serial, old[0])
        if work is None or work["done"] > 0:
            stands = False
        elif work["expected"] >= STANDS_STILL:
            stands = True
            self.alarm(self.db, serial, "not_working",
                       f"it is connected, but did none of {work['expected']} units of work since its report before, or its start")
        else:
            stands = was == "not_working"       # too little to tell: as it was
        if problems:
            self.alarm(self.db, serial, "problem", "it reports: " + ", ".join(problems))
        self.db.execute("UPDATE platform.device SET health = %s WHERE serial = %s",
                        ("not_working" if stands else "problem" if problems else "well", serial))
        self._over(serial, [k for k, there in (("not_working", stands), ("problem", problems), ("no_health", False))
                            if not there])

    def _over(self, serial: str, kinds: list[str]) -> None:
        """The device says so. The alarm stays until a person closes it: what
        comes and goes would be gone before anybody saw it."""
        self.db.execute("UPDATE platform.alarm SET detail = 'Over, it says now. It was: ' || detail WHERE serial = %s "
                        "AND kind = ANY(%s) AND closed_at IS NULL AND NOT starts_with(detail, 'Over, ')", (serial, kinds))

    def silent(self) -> None:
        """Connected, able to report, and quiet for two intervals and more:
        something inside is broken."""
        for serial, last_s, heard in self.db.execute(
                f"SELECT d.serial, (h.body->>'interval_s')::int, greatest(h.received_at, r.received_at, {LIFTED_AT}) "
                "FROM platform.device d JOIN platform.registration r ON r.id = d.registration "
                "LEFT JOIN LATERAL (SELECT received_at, body FROM telemetry.health_report t WHERE t.serial = d.serial::text "
                "ORDER BY id DESC LIMIT 1) h ON true WHERE d.online AND d.access <> 'blocked' AND r.answer <> 'refused' "
                "AND d.health IS DISTINCT FROM 'silent' AND (h.body IS NOT NULL OR EXISTS (SELECT 1 FROM "
                "platform.config_domain c WHERE c.serial = d.serial AND c.domain = 'health' AND c.reported IS NOT NULL)) "
                f"AND greatest(h.received_at, r.received_at, {LIFTED_AT}) < now() - make_interval(secs => 2 * coalesce("
                "(h.body->>'interval_s')::int, 300) + %s)", (GRACE_S,)).fetchall():
            every = self._interval(serial, last_s)
            with self.db.transaction():
                row = self.db.execute("UPDATE platform.device SET health = 'silent' WHERE serial = %s AND "
                                      "%s < now() - make_interval(secs => %s) RETURNING 1",
                                      (serial, heard, 2 * every + GRACE_S)).fetchone()
                if row is not None:
                    self.alarm(self.db, serial, "no_health",
                               f"it is connected, and has sent no health report for two times {every} s")

    def _interval(self, serial: str, last_s: int | None) -> int:
        """The longer of the last report's and the configuration's: after a
        change to a longer one, the last report still names the shorter."""
        set_s = self.device(serial)
        return max(last_s or 0, set_s) or USUAL_S


def configured(rec, contents) -> int:
    """The interval that the device says it is configured with. 0: it has no
    such domain. Without a number in it, the product's own, which we take to
    be the usual one."""
    view = rec.view.get("health")
    if view is None:
        return 0
    try:
        value = dcbor.decode(contents["health", view["schema"], view["content"]]).get("interval_s", USUAL_S)
    except (KeyError, ValueError, AttributeError):
        return USUAL_S
    return value if isinstance(value, int) and 0 < value <= 86400 else USUAL_S
