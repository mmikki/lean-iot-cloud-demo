"""Holds a device, and then shuts it out, without waiting for a person (the client's cloud guide, section 5). Only for what a
healthy device never does and what can't be blamed on another: the broker takes the name from the certificate. Everything else
stays an alarm.

The rules narrow at once, in the transaction of whoever saw it. The connection ends after it (demo/requests.py)."""

from __future__ import annotations

import os
import time

from psycopg import Connection

ACTS = os.environ.get("ACT_BY_ITSELF", "yes") == "yes"
MOST = int(os.environ.get("ACT_MOST", "10"))        # devices in an hour. More at once is a fault of ours, or somebody's plan
GOES_ON_S = 60          # after the hold: what was on its way before doesn't count
LAST_WORD_S = 1         # until its connection ends: the answer `refused`, and why, arrives before it
FLEET = "*"             # an alarm's serial number, which no device can have
HELD, SHUT_OUT = "held_by_itself", "shut_out_by_itself"
BY_PERSONS = "release_done", "unblock_done"


def own(serial: str, topic: str) -> bool:
    return topic.startswith((f"d2c/{serial}/", f"c2d/{serial}/"))


class Watch:
    def __init__(self, db: Connection, alarm, audit, narrow):
        self.db, self.alarm, self.audit, self.narrow = db, alarm, audit, narrow
        self.to_end: list[tuple[float, str, str]] = []      # from when, hold or block, and whose connection must end

    def suspect(self, serial: str) -> str | None:
        """What we did to it by ourselves, until a person let it go."""
        return self._last(serial)[0]

    def _last(self, serial: str) -> tuple[str | None, bool]:
        row = self.db.execute("SELECT action, at < now() - make_interval(secs => %s) FROM platform.audit WHERE serial = %s "
                              "AND action = ANY(%s) ORDER BY id DESC LIMIT 1",
                              (GOES_ON_S, serial, [HELD, SHUT_OUT, *BY_PERSONS])).fetchone()
        return (None, False) if row is None or row[0] in BY_PERSONS else row

    def saw(self, serial: str, access: str, what: str, *, further: bool) -> str:
        """In a transaction, with the device locked. `further`: shut it out if it goes on. What to add to the alarm."""
        if not ACTS or access == "blocked":
            return ""
        done, long_ago = self._last(serial)
        if done is not None and access == "limited" and not (further and long_ago):
            return ". It is held"
        others = self.db.execute("SELECT count(DISTINCT serial) FROM platform.audit WHERE action = ANY(%s) AND serial <> %s "
                                 "AND at > now() - interval '1 hour'", ([HELD, SHUT_OUT], serial)).fetchone()[0]
        if others >= MOST:
            self.alarm(self.db, FLEET, "many_suspects", f"{others} devices were held or shut out within an hour without a "
                       f"person, so no more are until some of that hour has passed. Is it a fault of ours? The latest: {serial}, "
                       f"{what}")
            return ". Nothing is done: too many devices were held or shut out in this hour"
        shut = done is not None and access == "limited"
        self.narrow(serial, "blocked" if shut else "limited", f"without a person: {what}"[:200])
        self.audit(self.db, "worker", SHUT_OUT if shut else HELD, serial, why=what[:300])
        self.to_end.append((time.monotonic() + LAST_WORD_S, "block" if shut else "hold", serial))
        return ". It went on after its hold, and is shut out" if shut else ". It is held"
