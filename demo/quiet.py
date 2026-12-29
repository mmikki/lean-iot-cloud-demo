"""A device that says nothing any more. One with the client's monitor restarts itself after three days without an answer: a
person should know before (the client's cloud guide, section 5)."""

from __future__ import annotations

import os

from psycopg import Connection

QUIET_S = int(os.environ.get("QUIET_S", "129600"))      # a day and a half: three checks
MANY = 10               # more than these within an hour are one alarm: the cloud or the network, not the devices
FLEET = "*"             # that alarm's serial number, which no device can have

# Not connected; or connected, and its checks have stopped. A device sends its next check one interval after our last answer,
# also to a registration: so that counts as one. A held device sends none. Never before we have listened for as long ourselves.
IS_QUIET = """
    SELECT d.serial::text, NOT d.online AS away
    FROM platform.device d LEFT JOIN platform.registration r ON r.id = d.registration, platform.worker w
    WHERE d.quiet_at IS NULL AND d.access <> 'blocked' AND w.broker AND w.beat_at > now() - interval '10 seconds'
      AND w.since < now() - make_interval(secs => %(s)s)
      AND CASE WHEN NOT d.online THEN d.away_at < now() - make_interval(secs => %(s)s)
          ELSE d.access = 'released' AND r.answer = 'stored'
              AND d.check_at IS NOT NULL AND greatest(d.check_at, r.answered_at) < now() - make_interval(secs => %(s)s) END
    ORDER BY d.serial"""


def over(db: Connection, serials: list[str], kind: str, how: str) -> None:
    db.execute("UPDATE platform.alarm SET detail = left('Over, ' || %s || '. It was: ' || detail, 500) "
               "WHERE serial = ANY(%s) AND kind = %s AND closed_at IS NULL AND NOT starts_with(detail, 'Over, ')",
               (how, serials, kind))


class Quiet:
    def __init__(self, db: Connection, alarm):
        self.db, self.alarm = db, alarm

    def look(self) -> None:
        """`quiet_at` remembers whom a person was told of: an alarm that is closed doesn't come again for the same silence."""
        with self.db.transaction():
            self._heard_again()
            new = self.db.execute(IS_QUIET, {"s": QUIET_S}).fetchall()
            if not new:
                return
            self.db.execute("UPDATE platform.device SET quiet_at = now() WHERE serial = ANY(%s)", ([s for s, _ in new],))
            lately = self.db.execute("SELECT count(*) FROM platform.device "
                                     "WHERE quiet_at > now() - interval '1 hour'").fetchone()[0]
            hours = f"{QUIET_S / 3600:g} hours"
            if lately > MANY:
                names = ", ".join(s for s, _ in new[:5]) + (", ..." if len(new) > 5 else "")
                self.alarm(self.db, FLEET, "quiet", f"{lately} devices were noticed within an hour that have been quiet for "
                           f"{hours}. Look at the cloud and the network first. The latest: {names}")
                return
            for serial, away in new:
                self.alarm(self.db, serial, "quiet", f"it hasn't been connected for {hours}" if away else
                           f"it is connected, but there was no check for {hours}: it may restart itself")

    def _heard_again(self) -> None:
        """The alarm stays until a person closes it, as those of the health report."""
        back = [s for s, in self.db.execute(
            "UPDATE platform.device d SET quiet_at = NULL FROM platform.registration r WHERE r.id = d.registration "
            "AND greatest(d.check_at, r.received_at) > d.quiet_at RETURNING d.serial::text")]
        if not self.db.execute("SELECT EXISTS (SELECT 1 FROM platform.device WHERE quiet_at IS NOT NULL)").fetchone()[0]:
            back.append(FLEET)
        over(self.db, back, "quiet", "heard again")
