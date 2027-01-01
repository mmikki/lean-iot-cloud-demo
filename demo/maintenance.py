"""Updates and restarts of devices (docs/software-updates.md, sections 6 and
7): the orders, the firmware piece by piece, and what became of them.

A device can't answer an order, as a held one may send no reply. It tells in
its next registration. So the state here is what the device last said, or
that it has said nothing in time."""

from __future__ import annotations

import json
import os
import uuid

import psycopg
from psycopg import Connection

from .contract import Invalid, read_json
from .publish import VERSION

ORDER_RETRY_S = int(os.environ.get("ORDER_RETRY_S", "30"))
# The device's own limits are 60 minutes for reading and 15 for the trial.
LIMIT_S = {"update": int(os.environ.get("UPDATE_LIMIT_S", "5400")), "restart": int(os.environ.get("RESTART_LIMIT_S", "300"))}
MOST_IN_A_PIECE = 4096
# What the device says of an update, and what that makes of the order.
SAYS = {"installing": "taken", "restart": "taken", "trial": "trial", "installed": "installed", "went_back": "went_back",
        "refused": "refused", "failed": "failed"}
OPEN = ("waiting", "sent", "taken", "trial")
WHY = {"went_back": "it was tried, and the old version runs again. Find out why before you order it again",
       "refused": "the device found its signature, its model or its version wrong",
       "failed": "the device couldn't read or write it",
       "no_word": "nothing was heard of it in time. The device may need a visit"}


def piece(db: Connection, serial: str, payload: bytes) -> tuple[str, bytes] | None:
    """Part of a file, for a device that has been ordered to take it. None for
    any other: the firmware isn't encrypted. Nothing is remembered between
    two questions, but the first one shows that the order arrived."""
    ask = read_json(payload, 256)
    version, place, at, length = (ask.get(k) for k in ("version", "place", "at", "len"))
    if not isinstance(version, str) or not VERSION.fullmatch(version) or place not in ("A", "B") \
            or type(at) is not int or type(length) is not int or not 0 <= at < 2**24 or not 0 < length <= MOST_IN_A_PIECE:
        raise Invalid("not a question for a piece of firmware")
    row = db.execute("SELECT o.id, o.state, substring(f.content FROM %s FOR %s) FROM platform.maintenance_order o "
                     "JOIN platform.device d ON d.serial = o.serial JOIN platform.registration g ON g.id = d.registration "
                     "JOIN platform.release_file f ON f.version = o.version AND f.place = %s "
                     "AND f.model = g.body->'platform'->>'model' "
                     "WHERE o.serial = %s AND o.version = %s AND o.state IN ('sent', 'taken')",
                     (at + 1, length, place, serial, version)).fetchone()
    if row is None:
        return None
    if row[1] == "sent":
        db.execute("UPDATE platform.maintenance_order SET state = 'taken' WHERE id = %s", (row[0],))
    return f"c2d/{serial}/fw/{version}/{place}/{at}", row[2]


class Orders:
    def __init__(self, db: Connection, alarm, audit):
        self.db, self.alarm, self.audit = db, alarm, audit

    def heard(self, serial: str, body: dict) -> None:
        """What a registration says of the device's orders. It is a stranger's
        text, and whatever it says, the registration must still be answered:
        a version on trial goes back without an answer."""
        app = body.get("app")
        if not isinstance(app, dict):
            return
        update = app.get("update")
        if isinstance(update, dict) and isinstance(update.get("result"), str) and update["result"] in SAYS:
            ident = _ident(update.get("id"))
            if ident is None and update.get("id") == "-":       # its storage lost the ID, not the result
                row = self.db.execute("SELECT id FROM platform.maintenance_order WHERE serial = %s AND kind = 'update' "
                                      "AND state IN ('sent', 'taken', 'trial') AND version::text = %s",
                                      (serial, str(update.get("version")))).fetchone()
                ident = row and row[0]
            if ident is not None:
                self._becomes(serial, ident, "update", SAYS[update["result"]])
        last = _ident(app.get("last_order"))
        if last is not None:
            self._becomes(serial, last, "restart", "done")

    def _becomes(self, serial: str, ident: uuid.UUID, kind: str, state: str) -> None:
        """A device repeats its last result at each registration: only a change counts."""
        # Under way only from another open state. A result counts late too, and
        # an installed version can still give way to the old one.
        before = ("sent", "taken", "trial") if state in OPEN else ("sent", "taken", "trial", "expired", "no_word") + (
            ("installed",) if state == "went_back" else ())
        row = self.db.execute(
            "UPDATE platform.maintenance_order SET state = %s, finished_at = CASE WHEN %s THEN NULL ELSE now() END, "
            "runs_from = CASE WHEN %s THEN coalesce(runs_from, now()) ELSE runs_from END "
            "WHERE id = %s AND serial = %s AND kind = %s AND state <> %s AND state = ANY(%s) RETURNING version, again_for, "
            "(SELECT r.state IN ('first', 'watching', 'rest') FROM platform.rollout r WHERE r.id = rollout)",
            (state, state in OPEN, state in ("trial", "installed"), ident, serial, kind, state, list(before))).fetchone()
        if row is None:
            return
        version, again_for, rolling = row
        self.audit(self.db, "worker", f"{kind}_{state}", serial, order=ident.hex,
                   **({"version": version} if version else {}))
        if state == "failed" and again_for is None and rolling and self._once_more(ident):
            return
        if state in WHY and not rolling:        # a rollout that goes on is stopped by it, with an alarm of its own
            twice = ", twice" if state == "failed" and again_for else ""
            self.alarm(self.db, serial, "update_failed", f"{version}: {WHY[state]}{twice}")

    def _once_more(self, ident: uuid.UUID) -> bool:
        try:
            with self.db.transaction():
                return self.db.execute(
                    "INSERT INTO platform.maintenance_order (kind, serial, version, no_way_back, rollout, "
                    "created_by, expires_at, again_for) "
                    "SELECT kind, serial, version, no_way_back, rollout, created_by, now() + (expires_at - created_at), id "
                    "FROM platform.maintenance_order WHERE id = %s ON CONFLICT DO NOTHING", (ident,)).rowcount == 1
        except (psycopg.errors.InsufficientPrivilege, psycopg.errors.CheckViolation, psycopg.errors.RaiseException):
            return False        # whoever ordered it may no longer do so, or the device has had too many

    def due(self) -> list[tuple[str, bytes, int]]:
        """The orders to send now: topic, message, and how long it is good for.
        For a device that is connected and has its registration's answer, held
        or not. Sent again with the same ID, which a device does once, until it
        shows that it has it."""
        with self.db.transaction():
            self.db.execute("UPDATE platform.maintenance_order SET state = 'expired', finished_at = now() "
                            "WHERE state = 'waiting' AND expires_at <= now()")
            for ident, serial, kind, version, rolling in self.db.execute(
                    "UPDATE platform.maintenance_order SET state = 'no_word', finished_at = now() "
                    "WHERE state IN ('sent', 'taken', 'trial') AND sent_at < now() - make_interval(secs => "
                    "CASE kind WHEN 'update' THEN %s ELSE %s END) RETURNING id, serial, kind, version, "
                    "(SELECT r.state IN ('first', 'watching', 'rest') FROM platform.rollout r WHERE r.id = rollout)",
                    (LIMIT_S["update"], LIMIT_S["restart"])).fetchall():
                self.audit(self.db, "worker", f"{kind}_no_word", serial, order=ident.hex)
                if not rolling:
                    self.alarm(self.db, serial, f"{kind}_failed", f"{version or 'restart'}: {WHY['no_word']}")
            rows = self.db.execute(
                "UPDATE platform.maintenance_order o SET state = 'sent', attempts = attempts + 1, "
                "sent_at = coalesce(sent_at, now()), next_try_at = now() + make_interval(secs => %s) "
                "FROM platform.device d JOIN platform.registration r ON r.id = d.registration, platform.operator p "
                "WHERE d.serial = o.serial AND p.name = o.created_by AND p.can_maintain AND o.state IN ('waiting', 'sent') "
                "AND o.next_try_at <= now() AND o.expires_at > now() AND d.online AND d.access <> 'blocked' "
                "AND r.answer IN ('stored', 'hold') AND (o.rollout IS NULL OR EXISTS (SELECT 1 FROM platform.rollout x "
                "WHERE x.id = o.rollout AND x.state IN ('first', 'watching', 'rest'))) "
                "RETURNING o.id, o.kind, o.serial, o.version, extract(epoch FROM o.expires_at - now())",
                (ORDER_RETRY_S,)).fetchall()
        return [(f"c2d/{serial}/maint", json.dumps({"op": kind, "id": ident.hex} | ({"version": version} if version else {}),
                                                   separators=(",", ":")).encode(), max(1, int(left)))
                for ident, kind, serial, version, left in rows]


def _ident(text) -> uuid.UUID | None:
    try:
        return uuid.UUID(hex=text) if isinstance(text, str) and len(text) == 32 else None
    except ValueError:
        return None
