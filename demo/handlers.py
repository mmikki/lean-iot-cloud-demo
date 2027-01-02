"""What the back end does with a device's message, and with an operator's
request. Each is one transaction that locks the device's row first; what it
returns is sent after the commit: store, then answer."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import re
import uuid
from dataclasses import dataclass

import dcbor
import psycopg
import recon
from cloud import REJECTED, Cloud
from psycopg import Connection
from psycopg.types.json import Jsonb

from . import config_store
from .changes import Changes
from .contract import NAME, SERIAL, Invalid, cbor_as_json, check, read_cbor, read_json
from .fleet import HELD, WHY
from .health import Health, configured
from .maintenance import Orders, piece
from .quiet import Quiet
from .restarts import Restarts
from .rollout import Rollouts
from .site_readings import SiteReadings
from .sites import Sites
from .telemetry import TelemetrySink, readings
from .traffic import Traffic
from .watch import Watch
from .watch import own as is_own

# What a device gets when it is released for the first time: its telemetry
# is off until the cloud turns it on.
FIRST_CONFIG = {"telemetry": (1, {"enabled": True, "interval_s": 5})}
COMMAND_RETRY_S = int(os.environ.get("COMMAND_RETRY_S", "10"))
REFUSED_PAUSE_S = 60    # after `too_often`: the reference device has its whole share again by then
UNREGISTERED_S = 60     # after connecting: what comes earlier may be from the connection before, or an old client's old message
NO_REPORT_S = int(os.environ.get("NO_REPORT_S", "120"))
KEEP_REGISTRATIONS = 20
COMMAND_ID = re.compile(r"[A-Za-z0-9._:-]{1,32}", re.ASCII)
CONFIG_TYPES = ("state", "content", "audit")


log = logging.getLogger("handlers")


@dataclass
class Send:
    topic: str
    payload: bytes
    qos: int = 0
    expires_s: int | None = None


def database_away(e: Exception) -> bool:
    """The database's fault, not that of what we asked: try the same again
    later. A statement past one of its limits would fail for ever, though
    psycopg counts it with these."""
    return isinstance(e, (psycopg.OperationalError, psycopg.InterfaceError)) \
        and not isinstance(e, psycopg.errors.ProgramLimitExceeded)


def alarm(db: Connection, serial: str, kind: str, detail: str) -> None:
    """One open for each device and kind, counted. One that was over, and that nobody has closed yet, begins anew."""
    db.execute("INSERT INTO platform.alarm (serial, kind, detail) VALUES (%s, %s, %s) ON CONFLICT (serial, kind) "
               "WHERE closed_at IS NULL DO UPDATE SET count = platform.alarm.count + 1, last_at = now(), "
               "began_at = CASE WHEN starts_with(platform.alarm.detail, 'Over, ') THEN now() ELSE platform.alarm.began_at END, "
               "detail = excluded.detail", (serial, kind, detail[:500]))


def audit(db: Connection, actor: str, action: str, serial: str | None, **detail) -> None:
    db.execute("INSERT INTO platform.audit (actor, action, serial, detail) VALUES (%s, %s, %s, %s)",
               (actor, action, serial, Jsonb(detail)))


class Handlers:
    def __init__(self, db: Connection, sink: TelemetrySink, now=lambda: dt.datetime.now(dt.UTC)):
        self.db, self.sink, self.now = db, sink, now
        self.restarts = Restarts(db, alarm)
        self.health = Health(db, alarm, self._health_interval, self.restarts.reported)
        self.quiet, self.changes = Quiet(db, alarm), Changes(db, alarm)
        self.watch = Watch(db, alarm, audit, self.narrow)
        self.traffic = Traffic(db, alarm)
        self.site_readings = SiteReadings(db, alarm, sink, self._numbers, self.traffic.saw)
        self.sites = Sites(db, alarm, audit, self._cloud, self.site_readings.store)
        self.orders, self.rollouts = Orders(db, alarm, audit), Rollouts(db, alarm, audit)

    # --- From devices ------------------------------------------------------------

    def message(self, topic: str, payload: bytes) -> list[Send]:
        """The serial number is the topic's: the broker let nobody else
        publish there. Behind a gateway's name it is the gateway's word, which
        counts for its own site. A message we can't take is an alarm, not a
        crash."""
        parts = topic.split("/")
        if len(parts) < 3 or parts[0] != "d2c" or not SERIAL.fullmatch(parts[1]):
            return []
        serial, parts, via = parts[1], parts[2:], None
        rest, size = "/".join(parts), len(topic.encode()) + len(payload)
        self.traffic.saw(serial, size)
        try:
            with self.db.transaction():
                access = self._lock(serial)
                if parts[0] == "fwd":
                    if access != "released":
                        return []   # held, it speaks for nobody
                    self._has_registered(serial, rest)
                    if rest == "fwd/site/state":
                        return [s for d in self.sites.state(serial, payload) for s in self.tell_if_stored(d)]
                    if rest == "fwd/site/batch":
                        answer = self.site_readings.batch(serial, self.sites.site_of(serial), payload, self.now())
                        return [Send(f"c2d/{serial}/fwd/site/batch/ack", answer, 1)]
                    if not self.sites.speaks_for(serial, parts[1:]):
                        return []
                    via, serial, parts = serial, parts[1], parts[2:]
                    rest = "/".join(parts)
                    self.traffic.saw(serial, size)      # its own limit counts too: so a crazy one behind a gateway is named
                    access = self._lock(serial)
                if access == "blocked":
                    return []       # on its way when it was shut out
                if rest == "register":
                    return self._register(serial, access, payload, via)
                if parts[0] == "cfg" and len(parts) == 2 and parts[1] in CONFIG_TYPES:
                    return self._config(serial, parts[1], payload)
                if rest == "fw/get":
                    answer = piece(self.db, serial, payload)
                    if answer is None:
                        return []
                    for s in filter(None, (serial, via)):       # some hundreds in a row, for an update that we ordered
                        self.traffic.saw(s, -size, -1)
                    return [Send(*answer)]
                if rest == "health":
                    self.health.report(serial, payload, self.now())
                    return []
                if access != "released":
                    return []       # the broker refuses these; one may have been on its way
                if via is None:
                    self._has_registered(serial, rest)
                if rest in ("telemetry", "event"):
                    self.sink.store(readings(serial, self._numbers(rest, payload), self.now()))
                elif rest == "reply":
                    self._reply(serial, payload)
                elif rest == "check":
                    return self._check(serial, payload)
                return []
        except Exception as e:
            if database_away(e):
                raise       # not the message's fault, and it isn't acknowledged
            # Not only Invalid: whatever a hostile message can raise, it
            # must not stop the worker, or it would come again and again.
            if not isinstance(e, Invalid):
                log.exception("a message on %r", topic)
            with self.db.transaction():
                self._lock(serial)
                alarm(self.db, serial, "invalid_message", f"{rest[:64]}: {e if isinstance(e, Invalid) else type(e).__name__}"
                      + (f", by {via}" if via else ""))
            return []

    def _has_registered(self, serial: str, rest: str) -> None:
        """A healthy device's application waits until its registration is answered, on each connection. One that doesn't is old,
        broken, or not what it says. By our own clock, when we heard of each: one we missed is no alarm."""
        if self.db.execute("SELECT connected_at < now() - make_interval(secs => %s) AND (registered_at >= connected_at) IS NOT "
                           "TRUE FROM platform.device WHERE serial = %s", (UNREGISTERED_S, serial)).fetchone()[0]:
            alarm(self.db, serial, "unregistered", f"it sent {rest[:200]}, and hasn't registered since it connected")

    def _numbers(self, rest: str, payload: bytes) -> dict:
        message = read_json(payload, 2048)
        if rest == "event":         # a button's press: its number, among names
            return {f"{rest}_{k}"[:32]: v for k, v in message.items() if isinstance(v, int) and not isinstance(v, bool)}
        return message

    def _lock(self, serial: str) -> str:
        """The device's row, locked: one writer for each device. A device we
        didn't know is added, limited, and an alarm."""
        row = self.db.execute("UPDATE platform.device SET seen_at = now() WHERE serial = %s RETURNING access",
                              (serial,)).fetchone()
        if row is None:
            self.db.execute("INSERT INTO platform.device (serial, expected, seen_at) VALUES (%s, false, now())", (serial,))
            alarm(self.db, serial, "unknown_device", "it has a certificate we trust, but the factory never told us of it")
            audit(self.db, "worker", "device_appeared", serial)
            return "limited"
        return row[0]

    def _register(self, serial: str, access: str, payload: bytes, via: str | None) -> list[Send]:
        body = read_json(payload)
        check("register", body)
        if body["serial"] != serial:
            answer, reason = "refused", "the serial number isn't the certificate's"
            # A mistake at the factory does it too, so it isn't shut out for that.
            what = f"it registers as {body['serial']}"
            # Nor behind a gateway: we have only the gateway's word that it was this one.
            more = f", by {via}" if via else self.watch.saw(serial, access, what, further=False)
            alarm(self.db, serial, "serial_mismatch", what + more)
        else:
            answer, reason = "hold", "not released"     # until the word below
        last = self.db.execute("SELECT r.id, r.body FROM platform.registration r JOIN platform.device d ON d.registration = r.id "
                               "WHERE d.serial = %s", (serial,)).fetchone()
        row = self.db.execute(
            # The same one again gets the same answer, but not by another way: `stored` holds for one connection.
            "INSERT INTO platform.registration AS r (serial, req, body, answer, via) VALUES (%s, %s, %s, %s, %s) ON CONFLICT "
            "(serial, req) DO UPDATE SET via = excluded.via, "
            "answer = CASE WHEN r.via IS DISTINCT FROM excluded.via THEN excluded.answer ELSE r.answer END RETURNING id",
            (serial, body["req"], Jsonb(body), answer, via)).fetchone()
        self.db.execute("UPDATE platform.device SET registration = %s, registered_at = now(), online = true WHERE serial = %s",
                        (row[0], serial))
        self.db.execute("DELETE FROM platform.registration WHERE serial = %s AND id <= (SELECT id FROM "
                        "platform.registration WHERE serial = %s ORDER BY id DESC OFFSET %s LIMIT 1)",
                        (serial, serial, KEEP_REGISTRATIONS))
        if answer != "refused":
            if last is not None and last[0] != row[0]:      # not the same one again
                self.restarts.registered(serial, last[1], body, via)
            if body["config"].get("model") == "recon":
                with self._cloud(serial) as cloud:
                    cloud.registered(serial, body["config"])
                    if body["config"].get("state") == _digest(cloud.devices[serial]):
                        self.db.execute("UPDATE platform.registration SET config_known = true WHERE id = %s", (row[0],))
            answer, reason = self.word(serial)
            self.orders.heard(serial, body)
        return [self.registration_answer(serial, body["req"], answer, reason)]

    def word(self, serial: str) -> tuple[str, str | None]:
        """Our current word on the device's registration, and its reason.
        `stored` opens the device's gate: only once it is released, and its
        configuration is what we want, or nothing of ours is on its way to
        it. What a technician changed on site doesn't hold it: that is a
        person's to decide, and shown. Behind a gateway, its site must let its
        readings pass before it sends one."""
        access, fleet, ident, answer, known, via, reconciled, pending = self.db.execute(
            f"SELECT d.access, {HELD}, r.id, r.answer, r.config_known, r.via::text, "
            "coalesce(r.body->'config'->>'model', '') = 'recon', "
            "EXISTS (SELECT 1 FROM platform.config_domain c WHERE c.serial = d.serial AND c.status = 'pending') "
            "FROM platform.device d JOIN platform.registration r ON r.id = d.registration WHERE d.serial = %s",
            (serial,)).fetchone()
        if answer == "refused":
            return "refused", "the serial number isn't the certificate's"
        if access != "released":
            now, reason = "hold", "not released"
        elif fleet:
            now, reason = "hold", WHY
        elif answer == "stored":
            return "stored", None       # for this connection: a later change doesn't shut the gate
        elif reconciled and not known:
            now, reason = "hold", "its configuration isn't what we want, or isn't known yet"
        elif reconciled and pending:
            now, reason = "hold", "its configuration is on its way"
        elif via is not None and not self.sites.lets_in(serial, via):
            now, reason = "hold", "its site hasn't heard of its release yet"
        else:
            now, reason = "stored", None
        if now != answer:
            self.db.execute("UPDATE platform.registration SET answer = %s, answered_at = now() WHERE id = %s", (now, ident))
        return now, reason

    def tell_if_stored(self, serial: str) -> list[Send]:
        """`stored`, at once, to a device that has been told `hold`."""
        row = self.db.execute("SELECT r.req FROM platform.registration r JOIN platform.device d ON d.registration = r.id "
                              "WHERE d.serial = %s AND r.answer = 'hold'", (serial,)).fetchone()
        if row is None or self.word(serial)[0] != "stored":
            return []
        return [self.registration_answer(serial, row[0], "stored", None)]

    def tell_hold(self, serial: str) -> list[Send]:
        """To one behind a gateway, whose connection isn't ours to end. It stops sending, and need not be refused."""
        row = self.db.execute("SELECT r.req FROM platform.registration r JOIN platform.device d ON d.registration = r.id "
                              "WHERE d.serial = %s AND r.via IS NOT NULL AND r.answer = 'stored'", (serial,)).fetchone()
        return [self.registration_answer(serial, row[0], "hold", "not released")] if row else []

    def registration_answer(self, serial: str, req: str, answer: str, reason: str | None) -> Send:
        message = {"v": 1, "req": req, "result": answer, "time": self.now().strftime("%Y-%m-%dT%H:%M:%SZ")}
        if reason:
            message["reason"] = reason
        check("register-ack", message)
        return Send(f"c2d/{serial}/register/ack", _json(message))

    def _reply(self, serial: str, payload: bytes) -> None:
        body = read_json(payload, 2048)
        try:
            ident = uuid.UUID(hex=str(body.get("id")))
        except ValueError:
            raise Invalid("a reply without a command's ID") from None
        self.db.execute("UPDATE platform.command SET state = 'answered', answer = %s, answered_at = now() "
                        "WHERE id = %s AND serial = %s AND state IN ('sent', 'expired')", (Jsonb(body), ident, serial))
        if body.get("error") == "too_often":
            self._refuses(serial, ident)

    def _refuses(self, serial: str, ident: uuid.UUID) -> None:
        """The device obeys only so many. We send fewer (db/schema.sql), so something is wrong. It says so once in a flood,
        and then nothing: so its others wait too, but never the one that makes it safe."""
        ours = self.db.execute("SELECT 1 FROM platform.command WHERE id = %s AND serial = %s", (ident, serial)).fetchone()
        alarm(self.db, serial, "commands_refused", "it refuses commands, as it gets too many: a fault, or somebody's plan"
              + ("" if ours else f". We never sent it the one it names, {ident.hex}: who did?"))
        self.db.execute("UPDATE platform.command SET next_try_at = now() + make_interval(secs => %s) WHERE serial = %s "
                        "AND state IN ('waiting', 'sent') AND platform.kind_of(body) <> 'off'", (REFUSED_PAUSE_S, serial))

    def _check(self, serial: str, payload: bytes) -> list[Send]:
        """The device asks whether anybody still hears it, and restarts
        itself after days without an answer. It is answered here, after the
        database, so that an answer means that all of it works."""
        ident = read_json(payload, 256).get("id")
        if not isinstance(ident, str) or not COMMAND_ID.fullmatch(ident):
            raise Invalid("a check without an ID")
        self.db.execute("UPDATE platform.device SET check_at = now() WHERE serial = %s", (serial,))
        return [Send(f"c2d/{serial}/check/ack", _json({"id": ident}))]

    # --- Configuration --------------------------------------------------------------

    def _cloud(self, serial: str) -> _OneDevice:
        return _OneDevice(self.db, serial)

    def _config(self, serial: str, kind: str, payload: bytes) -> list[Send]:
        message = read_cbor(payload)
        check(f"recon/{kind}", cbor_as_json(message))
        if kind == "content" and message["domain"] not in self._domains(serial):
            raise Invalid("the content of a domain it never reported")
        with self._cloud(serial) as cloud:
            before = dict(cloud.devices[serial].status)
            cloud.receive(serial, kind, message)
            for domain, status in cloud.devices[serial].status.items():
                if status == REJECTED and before.get(domain) != REJECTED:
                    alarm(self.db, serial, "config_rejected", f"{domain}: the device refused our change, or took it back")
        if kind == "state" and message.get("full"):
            self.db.execute("UPDATE platform.registration SET config_known = true WHERE id = "
                            "(SELECT registration FROM platform.device WHERE serial = %s)", (serial,))
        return cloud.sends(serial) + self.tell_if_stored(serial)

    def _health_interval(self, serial: str) -> int:
        with self.db.transaction():
            self._lock_only(serial)
            cloud = self._cloud(serial).cloud
            return configured(cloud.devices[serial], cloud.contents)

    def _domains(self, serial: str) -> set[str]:
        return {d for d, in self.db.execute("SELECT domain FROM platform.config_domain WHERE serial = %s", (serial,))}

    def resend_config(self) -> list[Send]:
        """The timer: changes and fetches not answered yet, for devices that
        are connected."""
        out = []
        for serial, in self.db.execute(
                "SELECT DISTINCT serial FROM platform.config_domain JOIN platform.device USING (serial) "
                "WHERE online AND access <> 'blocked' AND status IN ('pending', 'fetching')").fetchall():
            with self.db.transaction():
                self._lock_only(serial)
                with self._cloud(serial) as cloud:
                    cloud.resend(serial)
            out += cloud.sends(serial)
        return out

    def _lock_only(self, serial: str) -> str:
        return self.db.execute("SELECT access FROM platform.device WHERE serial = %s FOR UPDATE", (serial,)).fetchone()[0]

    # --- Commands ----------------------------------------------------------------------

    def commands(self) -> list[Send]:
        """Those whose time has come, for devices that are released, connected
        and registered, while the fleet isn't held. Sent again, with the same ID, until answered: also with
        `too_often`, which nobody but a person may send again."""
        with self.db.transaction():
            self.db.execute("UPDATE platform.command SET state = 'expired' "
                            "WHERE state IN ('waiting', 'sent') AND expires_at <= now()")
            rows = self.db.execute(
                "UPDATE platform.command c SET state = 'sent', attempts = attempts + 1, "
                "next_try_at = now() + make_interval(secs => %s) FROM platform.device d "
                "JOIN platform.registration r ON r.id = d.registration "
                "WHERE d.serial = c.serial AND c.state IN ('waiting', 'sent') AND c.next_try_at <= now() "
                f"AND d.access = 'released' AND d.online AND r.answer = 'stored' AND NOT {HELD} "
                "RETURNING c.id, c.serial, c.body, extract(epoch FROM c.expires_at - now())",
                (COMMAND_RETRY_S,)).fetchall()
        return [Send(f"c2d/{serial}/cmd", _json({**body, "id": ident.hex}), 1, max(1, int(left)))
                for ident, serial, body, left in rows]

    def maintenance(self) -> list[Send]:
        self.rollouts.step()
        return [Send(topic, message, 1, expires) for topic, message, expires in self.orders.due()]

    # --- What people must see ---------------------------------------------------------------

    def refused(self, serial: str, action: str, topic: str) -> None:
        """The broker refused it a topic. A device that keeps to its gate never
        tries one, so its software isn't what we think. Its own may be an old
        message, or the broker without its database. Another's never is."""
        own = is_own(serial, topic)
        if not SERIAL.fullmatch(serial) or (own and action != "publish"):
            return
        with self.db.transaction():
            access = self._lock(serial)
            if own and access == "released" and self.db.execute(f"SELECT {HELD}").fetchone()[0]:
                return      # it hasn't heard yet that the whole fleet is held: no fault of its own
            if access != "blocked":
                what = f"it tried to {'publish' if action == 'publish' else 'listen'} to {topic[:200]}"
                more = "" if own else self.watch.saw(serial, access, what, further=True)
                alarm(self.db, serial, "refused_publish" if action == "publish" else "refused_subscribe", what + more)

    def narrow(self, serial: str, access: str, reason: str) -> None:
        self.db.execute("UPDATE platform.device SET access = %s, access_reason = %s, access_at = now(), access_asked = now() "
                        "WHERE serial = %s", (access, reason, serial))
        self.registration_ends(serial)

    def registration_ends(self, serial: str) -> None:
        """No command goes on the strength of a registration from before."""
        self.db.execute("UPDATE platform.registration r SET answer = 'hold', answered_at = now() FROM platform.device d "
                        "WHERE d.registration = r.id AND d.serial = %s AND r.answer = 'stored'", (serial,))

    def silent(self) -> None:
        """Connected and registered a while ago, and no word of its
        configuration: we don't know what it runs with."""
        self.db.execute(
            "INSERT INTO platform.alarm (serial, kind, detail) SELECT d.serial, 'no_report', "
            "'it registered, but hasn''t reported its configuration' FROM platform.device d "
            "JOIN platform.registration r ON r.id = d.registration WHERE d.online AND d.access <> 'blocked' "
            "AND r.received_at < now() - make_interval(secs => %s) AND r.body->'config'->>'model' = 'recon' "
            "AND NOT r.config_known "
            "ON CONFLICT (serial, kind) WHERE closed_at IS NULL DO NOTHING", (NO_REPORT_S,))
        self.health.silent()
        self.sites.look()

    # --- Who comes and goes ---------------------------------------------------------------

    TAKEOVERS, TAKEOVERS_IN = 2, "30 minutes"

    def presence(self, serial: str, connected: bool, reason: str = "") -> None:
        if not SERIAL.fullmatch(serial):
            return
        with self.db.transaction():
            if connected:
                self._lock(serial)
                self.db.execute("UPDATE platform.device SET online = true, connected_at = now() WHERE serial = %s", (serial,))
                recent = self._count(serial, "connected", "5 minutes")
                if recent > 10:
                    alarm(self.db, serial, "flapping", f"{recent} connections in 5 minutes")
            elif reason in ("discarded", "takenover"):
                # Its session was taken by another connection of the same
                # identity: once is a device back before the broker missed
                # it; again and again, two devices with one identity.
                n = self._count(serial, "taken_over", self.TAKEOVERS_IN)
                if n >= self.TAKEOVERS:
                    alarm(self.db, serial, "clone", f"its session was taken over {n} times in {self.TAKEOVERS_IN}: "
                          "two devices with one identity, or a very poor network")
            else:
                # Unless it has gone over to a gateway since: that session was its old one.
                self.db.execute("UPDATE platform.device d SET online = false WHERE serial = %s AND NOT EXISTS (SELECT 1 FROM "
                                "platform.registration r WHERE r.id = d.registration AND r.via IS NOT NULL)", (serial,))

    def _count(self, serial: str, event: str, within: str) -> int:
        self.db.execute("INSERT INTO platform.presence (serial, event) VALUES (%s, %s)", (serial, event))
        return self.db.execute("SELECT count(*) FROM platform.presence WHERE serial = %s AND event = %s "
                               "AND at > now() - %s::interval", (serial, event, within)).fetchone()[0]


class _OneDevice:
    """The proof of concept's cloud with one device in it, loaded from the
    database and saved to it: `with ... as cloud`, in a transaction that has
    locked the device's row."""

    def __init__(self, db: Connection, serial: str):
        self.db, self.serial = db, serial
        self.cloud = Cloud()
        self.cloud.contents = config_store.Contents(db)
        self.cloud.devices[serial] = config_store.load(db, serial, self.cloud.contents)

        def sends(serial: str) -> list[Send]:
            out = []
            for _, kind, message in self.cloud.out:
                check(f"recon/{kind.replace('/', '-')}", cbor_as_json(message))
                out.append(Send(f"c2d/{serial}/cfg/{kind}", dcbor.encode(message)))
            return out
        self.cloud.sends = sends

    def __enter__(self) -> Cloud:
        return self.cloud

    def __exit__(self, kind, *_) -> None:
        if kind is None:
            config_store.save(self.db, self.cloud.devices[self.serial], self.cloud.contents)


def _digest(rec) -> str:
    """What a device in step with us announces as its `state`: each domain's
    schema and content's hash, ours where we want something."""
    want = {d: [v["schema"], v["content"]] for d, v in rec.view.items()}
    want |= {d: [schema, recon.h(content)] for d, (schema, content) in rec.desired.items()}
    return recon.h(dcbor.encode(want)).hex()


def _json(message: dict) -> bytes:
    return json.dumps(message, separators=(",", ":")).encode()


def valid_domain(name: str) -> bool:
    return NAME.fullmatch(name) is not None


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()
