"""The whole fleet held with one switch (docs/data-model.md, section 3). Not a hold on each device: what each may do stays as it
is, and counts again once the switch is off. The web part turns it, and the broker reads it from the database, so it counts
without us. What we do is to tell the devices: `hold` to all at once, so that they stop by themselves, and afterwards `stored`
to a few each second, or they would all send what they kept at the same moment."""

from __future__ import annotations

import logging
import time

from psycopg import Connection

log = logging.getLogger("fleet")
HELD = "EXISTS (SELECT 1 FROM platform.fleet_hold WHERE lifted_at IS NULL)"
LIFTED_AT = "(SELECT max(lifted_at) FROM platform.fleet_hold)"
WHY = "the whole fleet is held"
# Connected, as far as we know. For one behind a gateway that is the gateway's connection: `online` says more, and ends with
# the gateway's own hold.
REACHED = ("platform.device d JOIN platform.registration r ON r.id = d.registration "
           "LEFT JOIN platform.device g ON g.serial = r.via WHERE CASE WHEN r.via IS NULL THEN d.online ELSE g.online END")


class Fleet:
    def __init__(self, db: Connection, handlers):
        self.db, self.handlers = db, handlers
        self.tried: set[str] = set()        # since the last lifting
        self.of, self.next_at = None, 0.0

    def step(self) -> list:
        """All of it is in the database, so another worker goes on where this one stopped."""
        row = self.db.execute("SELECT id, lifted_at IS NOT NULL, per_second, restored_at IS NOT NULL FROM platform.fleet_hold "
                              "ORDER BY id DESC LIMIT 1").fetchone()
        if row is None:
            return []
        newest, lifted, pace, restored = row
        for ident, who, at in self.db.execute("SELECT id, held_by, held_at FROM platform.fleet_hold WHERE NOT rollouts_stopped "
                                              "ORDER BY id").fetchall():
            with self.db.transaction():
                self.handlers.rollouts.stop_all(at, f"{who} held the whole fleet")
                self.db.execute("UPDATE platform.fleet_hold SET rollouts_stopped = true WHERE id = %s", (ident,))
        if not lifted:
            self.db.execute("UPDATE platform.fleet_hold SET restored_at = now() "
                            "WHERE lifted_at IS NOT NULL AND restored_at IS NULL")
            return self._hold()
        return [] if restored else self._restore(newest, pace)

    def _hold(self) -> list:
        """Whoever hasn't been told yet: everybody at first, and later those we couldn't reach. Those behind a gateway first, as
        it may stop carrying messages once it is held itself."""
        with self.db.transaction():
            rows = self.db.execute(
                f"WITH w AS (SELECT r.id, r.via IS NULL AS direct FROM {REACHED} AND r.answer = 'stored') "
                "UPDATE platform.registration r SET answer = 'hold', answered_at = now() FROM w WHERE r.id = w.id "
                "RETURNING r.serial::text, r.req, w.direct").fetchall()
        if rows:
            log.info("the fleet is held: %d devices are told", len(rows))
        rows.sort(key=lambda row: row[2])
        return [self.handlers.registration_answer(serial, req, "hold", WHY) for serial, req, _ in rows]

    def _restore(self, hold: int, pace: int) -> list:
        """`stored` to those who may have it: word() decides, as always. The gateways first: nobody behind one is heard before.
        Whoever isn't connected, or must wait for its configuration or its site, is told when that is there."""
        if self.of != hold:
            self.of, self.tried = hold, set()
        elif time.monotonic() < self.next_at:
            return []
        self.next_at = time.monotonic() + 1
        serials = [s for s, in self.db.execute(
            f"SELECT d.serial::text FROM {REACHED} AND r.answer = 'hold' AND d.access = 'released' AND d.serial::text <> ALL(%s) "
            "ORDER BY d.gateway DESC, d.serial LIMIT %s", (list(self.tried), pace))]
        if not serials:
            self.db.execute("UPDATE platform.fleet_hold SET restored_at = now() WHERE id = %s", (hold,))
            log.info("the fleet's hold is over")
        self.tried.update(serials)
        sends = []
        for serial in serials:
            with self.db.transaction():
                self.handlers._lock_only(serial)
                sends += self.handlers.tell_if_stored(serial)
        return sends
