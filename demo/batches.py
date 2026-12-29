"""Many devices held, released, shut out or let in again, at a pace. A device whose connection the server ends is back within a
second: thousands at once would all come together (the client's cloud guide, section 5).

To hold or to shut out must count at once, and only the connections can wait. So each device is told `hold` first, and stops
sending. A second later the broker's rules are narrower, for all of them. Then their connections end, a few a second. Not the
other way round: a device whose message is refused, and whose connection then ends, takes that for a decision against it, and
stays away for up to 10 minutes."""

from __future__ import annotations

import logging
import time

from psycopg import Connection

from .broker import BrokerAway, BrokerError
from .handlers import Send, audit
from .requests import NEWER, Refused, Requests

log = logging.getLogger("batches")
QUIET_DOWN_S = 1        # from the word `hold` to the narrower rules: what a device sent before it has arrived
SUSPECT = "It was held or shut out without a person. Look at it, and decide about it alone"
NARROWS = {"hold": "limited", "block": "blocked"}


class Batches:
    def __init__(self, db: Connection, requests: Requests):
        self.db, self.requests = db, requests
        self.not_before = 0.0

    def step(self) -> list[Send]:
        """What is due now. All of it is in the database, so another worker goes on where this one stopped."""
        sends = []
        for ident, action, reason, pace, who, state, told, ended_by in self.db.execute(
                "SELECT id, action::text, reason, per_second, created_by, state, "
                "stage_at < now() - make_interval(secs => %s), ended_by FROM platform.batch "
                "WHERE finished_at IS NULL ORDER BY id", (QUIET_DOWN_S,)).fetchall():
            if ended_by is not None:
                self._end(ident, ended_by)
            elif state == "waiting" and action not in NARROWS:
                self._stage(ident, "going")
            elif state == "going":
                sends += self._some(ident, action, reason, pace, who)
            elif state == "waiting":
                sends += self._tell(ident, action, who)
            elif told:
                self._narrow(ident, action, reason)
        return sends

    def _tell(self, batch: int, action: str, who: str) -> list[Send]:
        with self.db.transaction():
            try:
                self.requests.check_authority(action, who)
            except Refused as e:
                self.db.execute("UPDATE platform.batch_device SET state = 'failed', result = %s, done_at = now() "
                                "WHERE batch = %s", (str(e), batch))
            self._stage(batch, "told")
            rows = self.db.execute(
                "SELECT d.serial::text, r.req FROM platform.batch_device p JOIN platform.device d USING (serial) "
                "JOIN platform.registration r ON r.id = d.registration JOIN platform.batch b ON b.id = p.batch "
                "WHERE p.batch = %s AND p.state = 'waiting' AND d.online AND r.answer = 'stored' "
                "AND d.access_asked <= b.created_at", (batch,)).fetchall()
        return [self.requests.handlers.registration_answer(serial, req, "hold", "not released") for serial, req in rows]

    def _narrow(self, batch: int, action: str, reason: str) -> None:
        """For all in one transaction. One that is shut out stays so, and the newest word on a device wins."""
        with self.db.transaction():
            self.db.execute("UPDATE platform.batch_device p SET state = CASE WHEN d.access_asked > b.created_at THEN 'skipped' "
                            "ELSE 'failed' END, result = CASE WHEN d.access_asked > b.created_at THEN %s "
                            "ELSE 'It is shut out, which is more than held' END, done_at = now() "
                            "FROM platform.device d, platform.batch b WHERE p.batch = %s AND b.id = p.batch "
                            "AND d.serial = p.serial AND p.state = 'waiting' "
                            "AND (d.access_asked > b.created_at OR (b.action = 'hold' AND d.access = 'blocked'))", (NEWER, batch))
            rows = self.db.execute("UPDATE platform.device d SET access = %s, access_reason = %s, access_at = now(), "
                                   "access_asked = b.created_at "
                                   "FROM platform.batch_device p, platform.batch b WHERE p.batch = %s AND p.serial = d.serial "
                                   "AND p.state = 'waiting' AND b.id = p.batch RETURNING d.serial::text, b.created_by",
                                   (NARROWS[action], reason, batch)).fetchall()
            for serial, who in rows:
                self.requests.handlers.registration_ends(serial)
                audit(self.db, who, f"{action}_done", serial, batch=batch, reason=reason)
            self._stage(batch, "going")

    def _some(self, batch: int, action: str, reason: str, pace: int, who: str) -> list[Send]:
        if time.monotonic() < self.not_before:
            return []
        sends = []
        room = pace - self.db.execute("SELECT count(*) FROM platform.batch_device WHERE batch = %s AND state <> 'skipped' "
                                      "AND done_at > now() - interval '1 second'", (batch,)).fetchone()[0]
        for serial, asked, newer in self.db.execute(
                "SELECT d.serial::text, b.created_at, d.access_asked > b.created_at "
                "FROM platform.batch_device p JOIN platform.device d USING (serial) JOIN platform.batch b ON b.id = p.batch "
                "WHERE p.batch = %s AND p.state = 'waiting' ORDER BY p.position LIMIT %s", (batch, max(0, room))).fetchall():
            state, result = "skipped", NEWER
            if not newer and action in NARROWS:
                try:
                    self.requests.after_narrowing(action, serial)
                    state, result = "done", None
                except BrokerAway as e:     # for all of them: later
                    log.warning("batch %s waits: %s", batch, e)
                    self.not_before = time.monotonic() + 5
                    return sends
                except BrokerError as e:
                    state, result = "failed", f"The access rules are changed, but {e}. Ask again, for this one alone."
                    audit(self.db, who, f"{action}_failed", serial, batch=batch, why=result)
            elif not newer and self.requests.handlers.watch.suspect(serial):
                result = SUSPECT
            elif not newer:
                more, state, result = self.requests.carry_out(action, serial, {"reason": reason}, who, asked, batch=batch)
                sends += more
            self.db.execute("UPDATE platform.batch_device SET state = %s, result = %s, done_at = now() "
                            "WHERE batch = %s AND serial = %s", (state, result, batch, serial))
        self._finish(batch, "done", "worker")
        return sends

    def _end(self, batch: int, who: str) -> None:
        with self.db.transaction():
            self.db.execute("UPDATE platform.batch_device SET state = 'skipped', result = 'The batch was ended', done_at = now() "
                            "WHERE batch = %s AND state = 'waiting'", (batch,))
            self._finish(batch, "ended", who)

    def _finish(self, batch: int, state: str, who: str) -> None:
        if self.db.execute("UPDATE platform.batch b SET state = %s, finished_at = now() WHERE id = %s AND NOT EXISTS "
                           "(SELECT 1 FROM platform.batch_device p WHERE p.batch = b.id AND p.state = 'waiting') RETURNING 1",
                           (state, batch)).fetchone():
            audit(self.db, who, f"batch_{state}", None, batch=batch)

    def _stage(self, batch: int, state: str) -> None:
        self.db.execute("UPDATE platform.batch SET state = %s, stage_at = now() WHERE id = %s", (state, batch))
