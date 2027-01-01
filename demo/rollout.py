"""An update of one or more devices, a few first (docs/software-updates.md,
section 6). It goes on only while every device says `installed`. Anything
else, silence too, stops it until a person decides. So does an alarm on a
device that it has updated, as long as there are others to be spared: a
version can install well and then do harm."""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass

import psycopg
from psycopg import Connection

from .maintenance import OPEN
from .publish import VERSION, number
from .watch import FLEET

log = logging.getLogger("rollout")
SAID = {"went_back": "went back to its old version", "refused": "refused it", "failed": "couldn't read or write it, twice",
        "expired": "wasn't there to be ordered in time", "no_word": "wasn't heard of in time"}
# Alarms that say nothing of a version: our own about a rollout, and the one about the cloud's certificates.
NOT_ITS_FAULT = ["rollout_stopped", "certificate"]


@dataclass
class Part:
    """One device's part in the rollout."""
    serial: str
    stands: str             # ok, open, bad or to do
    state: str | None       # its last order's
    passed: bool            # somebody continued without it
    alarm: str | None       # a new one since it runs the version. None too, if it is passed


def standing(state: str | None, passed: bool, runs: str | None, version: str) -> str:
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
        for ident, in self.db.execute("SELECT id FROM platform.rollout WHERE state IN ('first', 'watching', 'rest') "
                                   "ORDER BY id").fetchall():
            with self.db.transaction():
                self._go_on(ident)

    def _devices(self, rollout: int, version: str) -> list[Part]:
        """An alarm counts from when the device first ran the version, also one that a person has closed since."""
        return [Part(serial, standing(state, passed, runs, version), state, passed, None if passed else alarm)
                for serial, passed, runs, state, alarm in self.db.execute(
            "SELECT p.serial, p.passed, g.body->'app'->>'version', o.state, "
            "(SELECT replace(a.kind, '_', ' ') || ': ' || a.detail "
            "FROM platform.alarm a WHERE a.serial = p.serial::text AND a.began_at >= o.runs_from AND a.kind <> ALL(%s) "
            "AND o.state IN ('trial', 'installed') ORDER BY a.began_at LIMIT 1) FROM platform.rollout_device p "
            "JOIN platform.device d ON d.serial = p.serial LEFT JOIN platform.registration g ON g.id = d.registration "
            "LEFT JOIN LATERAL (SELECT state, runs_from FROM platform.maintenance_order m WHERE m.rollout = p.rollout "
            "AND m.serial = p.serial ORDER BY created_at DESC LIMIT 1) o ON true "
            "WHERE p.rollout = %s ORDER BY p.position", (NOT_ITS_FAULT, rollout))]

    def _decide(self, decision: int) -> None:
        rollout, what, who, may, state, version, older = self.db.execute(
            "SELECT c.rollout, c.decision, c.decided_by, p.can_maintain, r.state, r.version, "
            "EXISTS (SELECT 1 FROM platform.fleet_hold f WHERE f.held_at >= c.decided_at) FROM platform.rollout_decision c "
            "JOIN platform.operator p ON p.name = c.decided_by JOIN platform.rollout r ON r.id = c.rollout "
            "WHERE c.id = %s", (decision,)).fetchone()
        self.db.execute("UPDATE platform.rollout_decision SET applied = true WHERE id = %s", (decision,))
        # Asked for when it was right; it may have waited while things changed.
        if not may or state not in (("stopped",) if what == "continue" else ("first", "watching", "rest", "stopped")):
            return
        if what == "continue" and older:
            return      # the whole fleet was held after it
        if what == "end":
            self._halt(rollout, "ended", f"ended by {who}")
        else:
            # Whoever continues has seen what went wrong, and leaves those devices as they are. If it hadn't come to the rest yet,
            # the other first ones go first still, and are watched for the whole wait.
            bad = [p.serial for p in self._devices(rollout, version) if p.stands == "bad" or p.alarm]
            self.db.execute("UPDATE platform.rollout_device SET passed = true WHERE rollout = %s AND serial::text = ANY(%s)",
                            (rollout, bad))
            self.db.execute("UPDATE platform.rollout SET state = CASE WHEN rest_from IS NULL THEN 'first' ELSE 'rest' END, "
                            "why = NULL, run_by = %s, continued_at = now() WHERE id = %s", (who, rollout))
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
        for rollout, version in self.db.execute("SELECT id, version FROM platform.rollout WHERE state IN ('first', 'watching', "
                                                "'rest') AND created_at <= %s ORDER BY id FOR UPDATE", (before,)).fetchall():
            self._halt(rollout, "stopped", why)
            self.audit(self.db, "worker", "rollout_stopped", None, rollout=rollout, version=version, why=why)

    def _stop(self, rollout: int, version: str, serial: str, why: str) -> None:
        self._halt(rollout, "stopped", f"{serial} {why}")
        self.alarm(self.db, serial, "rollout_stopped", f"rollout {rollout} to {version}: the device {why}. "
                   "No more devices are ordered to take it until somebody decides")
        self.audit(self.db, "worker", "rollout_stopped", serial, rollout=rollout, version=version, why=why)

    def _go_on(self, rollout: int) -> None:
        version, state, first, at_once, no_way_back, run_by, lasts, waits, waited = self.db.execute(
            "SELECT version, state, first, at_once, no_way_back, run_by, order_lasts, wait > '0', watched_from + wait <= now() "
            "FROM platform.rollout WHERE id = %s FOR UPDATE", (rollout,)).fetchone()
        devices = self._devices(rollout, version)
        for p in devices:
            if p.stands == "bad":
                return self._stop(rollout, version, p.serial, SAID[p.state])
        if any(p.stands == "to do" or p.state == "waiting" for p in devices) and self._alarmed(rollout, version, devices):
            return
        group = devices[:first] if state == "first" else devices
        if all(p.stands == "ok" for p in devices):
            return self._becomes(rollout, version, "done")
        if state == "first" and all(p.stands == "ok" for p in group):
            # Those that had the version already, or that somebody left out, show nothing.
            if waits and any(p.state == "installed" and not p.passed for p in group):
                return self._becomes(rollout, version, "watching")
            self._becomes(rollout, version, "rest")
            group = devices
        elif state == "watching":
            if not waited:
                return
            self._becomes(rollout, version, "rest")
        room = at_once - sum(p.stands == "open" for p in devices)
        for p in [p for p in group if p.stands == "to do"][:max(0, room)]:
            if not self._order(rollout, version, p.serial, no_way_back, run_by, lasts):
                return

    def _becomes(self, rollout: int, version: str, state: str) -> None:
        self.db.execute("UPDATE platform.rollout SET state = %(s)s, "
                        "watched_from = CASE WHEN %(s)s = 'watching' THEN now() ELSE watched_from END, "
                        "rest_from = CASE WHEN %(s)s = 'rest' THEN now() ELSE rest_from END, "
                        "finished_at = CASE WHEN %(s)s = 'done' THEN now() END WHERE id = %(id)s", {"s": state, "id": rollout})
        self.audit(self.db, "worker", {"done": "rollout_done", "watching": "rollout_first_ones_watched",
                                       "rest": "rollout_first_ones_done"}[state], None, rollout=rollout, version=version)

    def _alarmed(self, rollout: int, version: str, devices: list[Part]) -> bool:
        """Only while it can spare somebody: one whose last order is sent has nothing left to stop."""
        for p in devices:
            if p.alarm:
                self._stop(rollout, version, p.serial, f"raised an alarm after its update. {p.alarm}")
                return True
        row = self.db.execute(
            "SELECT replace(a.kind, '_', ' ') || ': ' || a.detail FROM platform.alarm a, platform.rollout r WHERE r.id = %s "
            "AND a.serial = %s AND a.kind <> ALL(%s) AND a.began_at > greatest(r.created_at, r.continued_at) "
            "ORDER BY a.began_at LIMIT 1", (rollout, FLEET, NOT_ITS_FAULT)).fetchone()
        if row is None:
            return False
        # No alarm of our own, as there is that one.
        why = f"there is an alarm about many devices. {row[0]}"
        self._halt(rollout, "stopped", why)
        self.audit(self.db, "worker", "rollout_stopped", None, rollout=rollout, version=version, why=why)
        return True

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
