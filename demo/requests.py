"""What operators ask for, done by the worker (docs/architecture.md, A-9).
Each is checked again here: it may have waited while the device, or the
operator's rights, changed."""

from __future__ import annotations

import logging
import time
from datetime import datetime

from psycopg import Connection

from .broker import BrokerError, Emqx
from .contract import SERIAL
from .handlers import FIRST_CONFIG, Handlers, Send, audit, database_away, valid_domain
from .sites import LIST, ONE_BY_ONE

NEEDS_RELEASE = {"release", "block", "unblock", "move"}
ACCESS = {"release", "hold", "block", "unblock"}
NEWER = "Something else was asked for it since"


log = logging.getLogger("requests")


class Refused(Exception):
    """Why a request can't be done, for the operator to read."""


class Requests:
    def __init__(self, db: Connection, handlers: Handlers, broker: Emqx):
        self.db, self.handlers, self.broker = db, handlers, broker

    def next(self) -> list[Send] | None:
        """The oldest waiting request; None if there is none."""
        row = self.db.execute("SELECT id, kind, serial, args, requested_by, requested_at FROM platform.request "
                              "WHERE state = 'waiting' ORDER BY id LIMIT 1").fetchone()
        if row is None:
            return None
        ident, kind, serial, args, who, asked = row
        sends, state, result = self.carry_out(kind, serial, args, who, asked, request=ident)
        self.db.execute("UPDATE platform.request SET state = %s, result = %s, finished_at = now() WHERE id = %s",
                        (state, result, ident))
        return sends

    def carry_out(self, kind: str, serial: str, args: dict, who: str, asked: datetime,
                  **asked_in) -> tuple[list[Send], str, str | None]:
        """What to send, `done` or `failed`, and why it failed."""
        sends, state, result = [], "done", None
        try:
            with self.db.transaction():
                self.check_authority(kind, who)
                access = self.handlers._lock_only(serial)
                if kind in ACCESS:
                    self._newest(serial, asked)
                sends, after = getattr(self, f"_{kind}")(serial, access, args, who)
            # The rules are changed, and count from now on. What the broker
            # does besides comes after: if it fails, the operator is told
            # what holds and what doesn't.
            try:
                for step in after:
                    step(serial)
            except BrokerError as e:
                state, result = "failed", f"The access rules are changed, but {e}. Ask again."
        except Exception as e:
            if database_away(e):
                raise
            if not isinstance(e, Refused):
                log.exception("%s %s", kind, asked_in)
                e = "It failed inside the worker: see its log"
            sends, state, result = [], "failed", str(e)
        audit(self.db, who, f"{kind}_{state}", serial, **asked_in, **args, **({"why": result} if result else {}))
        return sends, state, result

    def after_narrowing(self, kind: str, serial: str) -> None:
        """What the broker does besides the rules, to hold a device or to shut it out."""
        if kind == "block":
            self.broker.shut_out(serial)
        self.broker.end_session(serial)

    def end_the_suspects(self) -> bool:
        """The connections of those that demo/watch.py has held or shut out. False: the broker's API failed, so later. If we
        stop before it, the rules are narrow all the same, and the ban list is put right by itself."""
        waiting = self.handlers.watch.to_end
        while waiting and waiting[0][0] <= time.monotonic():
            kind, serial = waiting[0][1:]
            try:
                self.after_narrowing(kind, serial)
            except BrokerError as e:
                log.warning("%s: %s", serial, e)
                return False
            waiting.pop(0)
        return True

    def check_authority(self, kind: str, who: str) -> None:
        row = self.db.execute("SELECT can_operate, can_release FROM platform.operator WHERE name = %s", (who,)).fetchone()
        if row is None or not row[kind in NEEDS_RELEASE]:
            raise Refused(f"{who} may not do this")

    def _newest(self, serial: str, asked: datetime) -> None:
        if not self.db.execute("UPDATE platform.device SET access_asked = %s WHERE serial = %s AND access_asked <= %s "
                               "RETURNING 1", (asked, serial, asked)).fetchone():
            raise Refused(NEWER)

    def _access(self, serial: str, access: str, reason: str) -> None:
        self.db.execute("UPDATE platform.device SET access = %s, access_reason = %s, access_at = now() WHERE serial = %s",
                        (access, reason, serial))

    def _release(self, serial, access, args, who):
        if access == "blocked":
            raise Refused("It is shut out. Let it in again first")
        self._access(serial, "released", args["reason"])
        site = self.handlers.sites.site_of(serial)      # none, unless it is a gateway
        with self.handlers._cloud(serial) as cloud:
            for domain, (schema, content) in ({"fwd": (1, ONE_BY_ONE)} if site else FIRST_CONFIG).items():
                if domain not in cloud.devices[serial].desired and cloud.devices[serial].status.get(domain) in (None, "ok"):
                    cloud.desire(serial, domain, schema, content)
            if site:
                self.handlers.sites.give(cloud, serial, site)
        # `stored` comes after the rules are wider, and once the device
        # reports the configuration it gets here.
        return cloud.sends(serial) + self.handlers.tell_if_stored(serial), ()

    def _hold(self, serial, access, args, who):
        if access == "blocked":
            raise Refused("It is shut out, which is more than held")
        self._access(serial, "limited", args["reason"])
        told = self.handlers.tell_hold(serial)
        self.handlers.registration_ends(serial)
        return told, (self.broker.end_session,)

    def _block(self, serial, access, args, who):
        self._access(serial, "blocked", args["reason"])
        self.handlers.registration_ends(serial)
        return [], (self.broker.shut_out, self.broker.end_session)

    def _unblock(self, serial, access, args, who):
        if access != "blocked":
            raise Refused("It isn't shut out")
        self._access(serial, "limited", args["reason"])
        return [], (self.broker.let_in,)

    def _move(self, serial, access, args, who):
        """To a site, or away from one. Its access stays as it is, and the lists follow (demo/sites.py)."""
        to = args["site"]
        if to is not None and not self.db.execute("SELECT 1 FROM platform.site WHERE name = %s", (to,)).fetchone():
            raise Refused("No such site")
        if serial == LIST:
            raise Refused("A device with this name can't be at a site")
        if not self.db.execute("UPDATE platform.device SET site = %s WHERE serial = %s AND NOT gateway RETURNING 1",
                               (to, serial)).fetchone():
            raise Refused("It is a gateway, and stays at its site")
        if self.handlers.sites.moved(serial):
            self.handlers.registration_ends(serial)
        return self.handlers.tell_if_stored(serial), ()

    def _readings(self, serial, access, args, who):
        """Of its site: by the store there, or one by one. The settings follow, step by step (demo/sites.py)."""
        site = self.handlers.sites.site_of(serial)
        if site is None:
            raise Refused("It is no gateway of a site")
        self.db.execute("UPDATE platform.site SET by_store = %s WHERE name = %s", (args["by_store"], site))
        return [], ()

    def _live(self, serial, access, args, who):
        """Somebody looks at its site's readings, and wants them within a second."""
        if self.handlers.sites.site_of(serial) is None:
            raise Refused("It is no gateway of a site")
        if why := self.handlers.sites.live(serial, args["minutes"]):
            raise Refused(why)
        return [], ()

    def _configure(self, serial, access, args, who):
        domain, schema, content = args["domain"], args["schema"], args["content"]
        self._domain(serial, domain)
        if domain == LIST and self.handlers.sites.site_of(serial):
            raise Refused("The cloud makes this list itself, from the devices of the site")
        with self.handlers._cloud(serial) as cloud:
            rec = cloud.devices[serial]
            view = rec.view.get(domain)
            if view is not None and view["schema"] != schema:
                raise Refused(f"The device has this domain in schema {view['schema']}")
            if rec.status.get(domain) in ("rejected", "conflict", "drifted", "unknown_base"):
                raise Refused("Someone must decide about this domain first: resolve it")
            if rec.status.get(domain) == "fetching":    # what we don't know yet is mostly a technician's: the same, in a moment
                raise Refused("The device has something new there, which is on its way to us. Look again in a moment")
            self._try(lambda: cloud.desire(serial, domain, schema, content))
        return cloud.sends(serial), ()

    def _resolve(self, serial, access, args, who):
        domain, how = args["domain"], args["how"]
        self._domain(serial, domain)
        if domain == LIST and how != "revert" and self.handlers.sites.site_of(serial):
            raise Refused("The cloud makes this list itself, so it can only be sent again: revert")
        with self.handlers._cloud(serial) as cloud:
            view = cloud.devices[serial].view.get(domain)
            if view is None:
                raise Refused("The device hasn't reported this domain")
            if [view["n"], view["e"]] != args["reported"]:
                raise Refused("The device has moved on since you looked. Look again")
            if cloud.devices[serial].status.get(domain) in ("ok", "pending", "fetching", None):
                raise Refused("There is nothing to decide")
            self._try(lambda: cloud.resolve(serial, domain, how, args.get("content"), by=who))
        return cloud.sends(serial), ()

    def _domain(self, serial: str, domain: str) -> None:
        if not valid_domain(domain):
            raise Refused("No such domain")
        if domain not in self.handlers._domains(serial) and domain not in FIRST_CONFIG:
            raise Refused("The device hasn't reported this domain")

    @staticmethod
    def _try(change) -> None:
        try:
            change()
        except (ValueError, TypeError, KeyError) as e:
            raise Refused(f"Not possible: {e}") from None

    def agree_on_who_is_shut_out(self) -> None:
        """The broker's ban list is a copy of the database, which wins."""
        want = {s for s, in self.db.execute("SELECT serial FROM platform.device WHERE access = 'blocked'")}
        have = self.broker.shut_out_now()
        # Those in a batch have their turn (demo/batches.py): here they would all lose their connection at once.
        in_a_batch = {s for s, in self.db.execute("SELECT p.serial FROM platform.batch_device p "
                                                  "JOIN platform.batch b ON b.id = p.batch "
                                                  "WHERE p.state = 'waiting' AND b.action = 'block'")}
        for serial in want - have - in_a_batch:
            self.broker.shut_out(serial)
            self.broker.end_session(serial)
        for serial in have - want:
            if SERIAL.fullmatch(serial):
                self.broker.let_in(serial)
