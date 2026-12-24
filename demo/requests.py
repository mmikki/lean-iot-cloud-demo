"""What operators ask for, done by the worker (docs/architecture.md, A-9).
Each is checked again here: it may have waited while the device, or the
operator's rights, changed."""

from __future__ import annotations

import logging

import psycopg
from psycopg import Connection

from .broker import BrokerError, Emqx
from .contract import SERIAL
from .handlers import FIRST_CONFIG, Handlers, Send, audit, valid_domain

NEEDS_RELEASE = {"release", "block", "unblock"}


log = logging.getLogger("requests")


class Refused(Exception):
    """Why a request can't be done, for the operator to read."""


class Requests:
    def __init__(self, db: Connection, handlers: Handlers, broker: Emqx):
        self.db, self.handlers, self.broker = db, handlers, broker

    def next(self) -> list[Send] | None:
        """The oldest waiting request; None if there is none."""
        row = self.db.execute("SELECT id, kind, serial, args, requested_by FROM platform.request "
                              "WHERE state = 'waiting' ORDER BY id LIMIT 1").fetchone()
        if row is None:
            return None
        ident, kind, serial, args, who = row
        sends, state, result = [], "done", None
        try:
            with self.db.transaction():
                self._check_authority(kind, who)
                access = self.handlers._lock_only(serial)
                sends, after = getattr(self, f"_{kind}")(serial, access, args, who)
            # The rules are changed, and count from now on. What the broker
            # does besides comes after: if it fails, the operator is told
            # what holds and what doesn't.
            try:
                for step in after:
                    step(serial)
            except BrokerError as e:
                state, result = "failed", f"The access rules are changed, but {e}. Ask again."
        except psycopg.OperationalError:
            raise
        except Exception as e:
            if not isinstance(e, Refused):
                log.exception("request %s", ident)
                e = "It failed inside the worker: see its log"
            sends, state, result = [], "failed", str(e)
        with self.db.transaction():
            self.db.execute("UPDATE platform.request SET state = %s, result = %s, finished_at = now() WHERE id = %s",
                            (state, result, ident))
            audit(self.db, who, f"{kind}_{state}", serial, request=ident, **args, **({"why": result} if result else {}))
        return sends

    def _check_authority(self, kind: str, who: str) -> None:
        row = self.db.execute("SELECT can_operate, can_release FROM platform.operator WHERE name = %s", (who,)).fetchone()
        if row is None or not row[kind in NEEDS_RELEASE]:
            raise Refused(f"{who} may not do this")

    def _access(self, serial: str, access: str, reason: str) -> None:
        self.db.execute("UPDATE platform.device SET access = %s, access_reason = %s, access_at = now() WHERE serial = %s",
                        (access, reason, serial))

    def _release(self, serial, access, args, who):
        if access == "blocked":
            raise Refused("It is shut out. Let it in again first")
        self._access(serial, "released", args["reason"])
        with self.handlers._cloud(serial) as cloud:
            for domain, (schema, content) in FIRST_CONFIG.items():
                if domain not in cloud.devices[serial].desired and cloud.devices[serial].status.get(domain) in (None, "ok"):
                    cloud.desire(serial, domain, schema, content)
        # The answer after the rules, in the same order for the device: its
        # gate opens only once the broker lets it through.
        sends = []
        row = self.db.execute("SELECT r.id, r.req FROM platform.registration r JOIN platform.device d "
                              "ON d.registration = r.id WHERE d.serial = %s AND r.answer = 'hold'", (serial,)).fetchone()
        if row:
            self.db.execute("UPDATE platform.registration SET answer = 'stored', answered_at = now() WHERE id = %s", (row[0],))
            sends.append(self.handlers.registration_answer(serial, row[1], "stored", None))
        return sends + cloud.sends(serial), ()

    def _hold(self, serial, access, args, who):
        if access == "blocked":
            raise Refused("It is shut out, which is more than held")
        self._access(serial, "limited", args["reason"])
        self._registration_ends(serial)
        return [], (self.broker.end_session,)

    def _block(self, serial, access, args, who):
        self._access(serial, "blocked", args["reason"])
        self._registration_ends(serial)
        return [], (self.broker.shut_out, self.broker.end_session)

    def _unblock(self, serial, access, args, who):
        if access != "blocked":
            raise Refused("It isn't shut out")
        self._access(serial, "limited", args["reason"])
        return [], (self.broker.let_in,)

    def _registration_ends(self, serial: str) -> None:
        """No command goes on the strength of a registration from before."""
        self.db.execute("UPDATE platform.registration r SET answer = 'hold', answered_at = now() FROM platform.device d "
                        "WHERE d.registration = r.id AND d.serial = %s AND r.answer = 'stored'", (serial,))

    def _configure(self, serial, access, args, who):
        domain, schema, content = args["domain"], args["schema"], args["content"]
        self._domain(serial, domain)
        with self.handlers._cloud(serial) as cloud:
            rec = cloud.devices[serial]
            view = rec.view.get(domain)
            if view is not None and view["schema"] != schema:
                raise Refused(f"The device has this domain in schema {view['schema']}")
            if rec.status.get(domain) in ("rejected", "conflict", "drifted", "unknown_base"):
                raise Refused("Someone must decide about this domain first: resolve it")
            self._try(lambda: cloud.desire(serial, domain, schema, content))
        return cloud.sends(serial), ()

    def _resolve(self, serial, access, args, who):
        domain, how = args["domain"], args["how"]
        self._domain(serial, domain)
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
        for serial in want - have:
            self.broker.shut_out(serial)
            self.broker.end_session(serial)
        for serial in have - want:
            if SERIAL.fullmatch(serial):
                self.broker.let_in(serial)
