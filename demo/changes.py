"""A change of its configuration that a device doesn't take, though it is connected. The device can't say why: to it, the change
never came. Without a word from us an operator would have to guess (docs/data-model.md, section 4)."""

from __future__ import annotations

import os

from psycopg import Connection

from .quiet import over

WAITS_S = int(os.environ.get("CHANGE_WAITS_S", "900"))      # a device that got too many takes the next within 10 minutes
JUST_BACK_S = min(60, WAITS_S)      # it, or we, may have been away: the change goes to it anew
KIND = "change_waits"


class Changes:
    def __init__(self, db: Connection, alarm):
        self.db, self.alarm = db, alarm

    def look(self) -> None:
        """`waits_told` remembers whom a person was told of: an alarm that is closed doesn't come again for the same wait."""
        with self.db.transaction():
            new = {s for s, in self.db.execute(
                "UPDATE platform.config_domain c SET waits_told = true FROM platform.device d "
                "JOIN platform.registration r ON r.id = d.registration WHERE d.serial = c.serial AND NOT c.waits_told "
                "AND c.waits_since < now() - make_interval(secs => %s) AND d.online AND d.access <> 'blocked' "
                "AND r.received_at < now() - make_interval(secs => %s) RETURNING c.serial::text", (WAITS_S, JUST_BACK_S))}
            for serial in sorted(new):
                waits = self.db.execute(
                    "SELECT string_agg(domain || ' since ' || to_char(waits_since AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI') || "
                    "' UTC', ', ' ORDER BY waits_since) FROM platform.config_domain WHERE serial = %s AND waits_told",
                    (serial,)).fetchone()[0]
                self.alarm(self.db, serial, KIND, f"it is connected, and doesn't take our change of {waits}. Does somebody else "
                           "change it too, so often that it takes no more for now? Or its storage takes no writes")
            taken = [s for s, in self.db.execute(
                "SELECT a.serial FROM platform.alarm a WHERE a.kind = %s AND a.closed_at IS NULL AND NOT EXISTS "
                "(SELECT 1 FROM platform.config_domain c WHERE c.serial::text = a.serial AND c.waits_told)", (KIND,))]
            over(self.db, taken, KIND, "nothing waits for it any more")
