"""An update of one or more devices, a few first (docs/software-updates.md,
section 6). It goes on only while every device says `installed`. Anything
else, silence too, stops it until a person decides."""

from __future__ import annotations

import datetime as dt
import logging

import psycopg
from psycopg import Connection

from .maintenance import OPEN
from .publish import VERSION, number

log = logging.getLogger("rollout")
SAID = {"went_back": "went back to its old version", "refused": "refused it", "failed": "couldn't read or write it, twice",
        "expired": "wasn't there to be ordered in time", "no_word": "wasn't heard of in time"}


def standing(state: str | None, passed: bool, runs: str | None, version: str) -> str:
    """One device's part in the rollout: ok, open, bad or to do."""
    if passed or state == "installed":
        return "ok"
    if state in OPEN:
        return "open"
    if state in SAID:
        return "bad"
    # Not ordered yet, or its order was taken back before it was sent.
    return "ok" if VERSION.fullmatch(runs or "") and number(runs) >= number(version) else "to do"


class Rollouts:
    def __init__(self, db: Connection, alarm, audit):
        self.db, self.alarm, self.audit = db, alarm, audit

    def step(self) -> None:
        for ident, in self.db.execute("SELECT id FROM platform.rollout_decision WHERE NOT applied ORDER BY id").fetchall():
            with self.db.transaction():
                self._decide(ident)
        for ident, in self.db.execute("SELECT id FROM platform.rollout WHERE state IN ('first', 'rest') ORDER BY id").fetchall():
            with self.db.transaction():
                self._go_on(ident)

    def _devices(self, rollout: int, version: str) -> list[tuple[str, str, str | None]]:
        """Each one's serial number, its standing, and its last order's state."""
        return [(serial, standing(state, passed, runs, version), state) for serial, passed, runs, state in self.db.execute(
            "SELECT p.serial, p.passed, g.body->'app'->>'version', o.state FROM platform.rollout_device p "
            "JOIN platform.device d ON d.serial = p.serial LEFT JOIN platform.registration g ON g.id = d.registration "
            "LEFT JOIN LATERAL (SELECT state FROM platform.maintenance_order m WHERE m.rollout = p.rollout "
            "AND m.serial = p.serial ORDER BY created_at DESC LIMIT 1) o ON true "
            "WHERE p.rollout = %s ORDER BY p.position", (rollout,))]

    def _decide(self, decision: int) -> None:
        rollout, what, who, may, state, version, older = self.db.execute(
            "SELECT c.rollout, c.decision, c.decided_by, p.can_maintain, r.state, r.version, "
            "EXISTS (SELECT 1 FROM platform.fleet_hold f WHERE f.held_at >= c.decided_at) FROM platform.rollout_decision c "
            "JOIN platform.operator p ON p.name = c.decided_by JOIN platform.rollout r ON r.id = c.rollout "
            "WHERE c.id = %s", (decision,)).fetchone()
        self.db.execute("UPDATE platform.rollout_decision SET applied = true WHERE id = %s", (decision,))
        # Asked for when it was right; it may have waited while things changed.
        if not may or state not in (("stopped",) if what == "continue" else ("first", "rest", "stopped")):
            return
        if what == "continue" and older:
            return      # the whole fleet was held after it
        if what == "end":
            self._halt(rollout, "ended", f"ended by {who}")
        else:
            # Whoever continues has seen what went wrong, and leaves those devices as they are.
            bad = [s for s, stands, _ in self._devices(rollout, version) if stands == "bad"]
            self.db.execute("UPDATE platform.rollout_device SET passed = true WHERE rollout = %s AND serial::text = ANY(%s)",
                            (rollout, bad))
            self.db.execute("UPDATE platform.rollout SET state = 'rest', why = NULL, run_by = %s WHERE id = %s", (who, rollout))
        self.audit(self.db, who, "rollout_continued" if what == "continue" else "rollout_ended", None,
                   rollout=rollout, version=version)

    def _halt(self, rollout: int, state: str, why: str) -> None:
        """No new orders. Those not sent are taken back; one that was sent can't be."""
        self.db.execute("UPDATE platform.maintenance_order SET state = 'cancelled', finished_at = now() "
                        "WHERE rollout = %s AND state = 'waiting'", (rollout,))
        self.db.execute("UPDATE platform.rollout SET state = %s, why = %s, finished_at = CASE WHEN %s = 'ended' THEN now() END "
                        "WHERE id = %s", (state, why, state, rollout))

    def stop_all(self, before: dt.datetime, why: str) -> None:
        """Those under way that were ordered before then. For the whole fleet's hold, which is no device's fault: no alarm."""
        for rollout, version in self.db.execute("SELECT id, version FROM platform.rollout WHERE state IN ('first', 'rest') "
                                                "AND created_at <= %s ORDER BY id FOR UPDATE", (before,)).fetchall():
            self._halt(rollout, "stopped", why)
            self.audit(self.db, "worker", "rollout_stopped", None, rollout=rollout, version=version, why=why)

    def _stop(self, rollout: int, version: str, serial: str, why: str) -> None:
        self._halt(rollout, "stopped", f"{serial} {why}")
        self.alarm(self.db, serial, "rollout_stopped", f"rollout {rollout} to {version}: the device {why}. "
                   "No more devices are ordered to take it until somebody decides")
        self.audit(self.db, "worker", "rollout_stopped", serial, rollout=rollout, version=version, why=why)

    def _go_on(self, rollout: int) -> None:
        version, state, first, at_once, no_way_back, run_by, lasts = self.db.execute(
            "SELECT version, state, first, at_once, no_way_back, run_by, order_lasts FROM platform.rollout "
            "WHERE id = %s FOR UPDATE", (rollout,)).fetchone()
        devices = self._devices(rollout, version)
        for serial, stands, last in devices:
            if stands == "bad":
                return self._stop(rollout, version, serial, SAID[last])
        group = devices[:first] if state == "first" else devices
        if all(stands == "ok" for _, stands, _ in group):
            state = "done" if len(group) == len(devices) else "rest"
            self.db.execute("UPDATE platform.rollout SET state = %s, finished_at = CASE WHEN %s = 'done' THEN now() END "
                            "WHERE id = %s", (state, state, rollout))
            self.audit(self.db, "worker", "rollout_done" if state == "done" else "rollout_first_ones_done", None,
                       rollout=rollout, version=version)
            group = devices
        room = at_once - sum(stands == "open" for _, stands, _ in devices)
        for serial in [s for s, stands, _ in group if stands == "to do"][:max(0, room)]:
            if not self._order(rollout, version, serial, no_way_back, run_by, lasts):
                return

    def _order(self, rollout: int, version: str, serial: str, no_way_back: bool, who: str, lasts: dt.timedelta) -> bool:
        """False: that stopped the rollout. A device with another order under
        way is left for later."""
        try:
            with self.db.transaction():
                self.db.execute("INSERT INTO platform.maintenance_order (kind, serial, version, no_way_back, created_by, "
                                "expires_at, rollout) VALUES ('update', %s, %s, %s, %s, now() + %s, %s) ON CONFLICT DO NOTHING",
                                (serial, version, no_way_back, who, lasts, rollout))
            return True
        except psycopg.errors.InsufficientPrivilege:
            why = f"can't be ordered: {who} may no longer do this"
        except psycopg.errors.CheckViolation:
            why = "would have no way back, and nobody has said that this is meant"
        except psycopg.errors.RaiseException as e:
            why = f"can't be ordered now. {e.diag.message_primary}"
        self._stop(rollout, version, serial, why)
        return False
