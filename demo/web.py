"""The web part: the API (api/openapi.yaml) and the pages. It never talks to
the broker: what must reach a device is a row the worker takes.
FOR DEMONSTRATION ONLY.

    uvicorn --factory demo.web:app
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import itertools
import logging
import os
import secrets
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Literal

import dcbor
import psycopg
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi import Path as InPath
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, model_validator
from recon import h

from .config_store import from_json
from .health import since
from .publish import VERSION, number
from .restarts import FAULTY
from .sites import BY_STORE

log = logging.getLogger("web")
STATIC = Path(__file__).parent / "static"
SESSION_HOURS = 8
Serial = Annotated[str, InPath(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")]
Domain = Annotated[str, InPath(pattern=r"^[a-z][a-z0-9_]{0,31}$")]
Limit = Annotated[int, Query(ge=1, le=200)]
Ident = Annotated[int, InPath(ge=1, le=2**62)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SignIn(Body):
    name: str = Field(max_length=32)
    password: str = Field(max_length=200)


class AccessChange(Body):
    action: Literal["release", "hold", "block", "unblock"]
    reason: str = Field(min_length=1, max_length=200)


class HoldFleet(Body):
    reason: str = Field(min_length=1, max_length=200)


class LiftFleet(HoldFleet):
    hold: int = Field(ge=1, le=2**62)       # the one that was seen: there may be another since, for another reason
    per_second: int = Field(5, ge=1, le=100)


class Move(Body):
    site: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")] | None
    reason: str = Field(min_length=1, max_length=200)


class Readings(Body):
    by_store: bool
    reason: str = Field(min_length=1, max_length=200)


class Live(Body):
    minutes: int = Field(ge=0, le=60)


class NewCommand(Body):
    do: str = Field(pattern=r"^[A-Za-z0-9._:-]{1,32}$")
    on: bool | None = None
    expires_in_s: int = Field(60, ge=1, le=86400)


class Configure(Body):
    schema_: int = Field(alias="schema", ge=1, le=2**31 - 1)
    content: dict


class Resolve(Body):
    how: Literal["adopt", "revert", "replace"]
    reported: Annotated[list[Annotated[int, Field(ge=0)]], Field(min_length=2, max_length=2)]
    content: dict | None = None

    @model_validator(mode="after")
    def _content(self):
        if (self.how == "replace") != (self.content is not None):
            raise ValueError("content goes with replace, and only with it")
        return self


class NewOrder(Body):
    op: Literal["restart"]
    expires_in_s: int = Field(3600, ge=1, le=604800)


def once_each(body):
    if len(set(body.devices)) != len(body.devices):
        raise ValueError("a device is there twice")
    return body


SerialText = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")]


class NewBatch(AccessChange):
    devices: Annotated[list[SerialText], Field(min_length=1, max_length=200)]
    per_second: int = Field(5, ge=1, le=100)
    _once_each = model_validator(mode="after")(once_each)


class NewRollout(Body):
    version: str = Field(pattern=r"^[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,5}$")
    devices: Annotated[list[SerialText], Field(min_length=1, max_length=200)]
    first: int = Field(1, ge=1, le=200)
    at_once: int = Field(10, ge=1, le=100)
    wait_s: int = Field(600, ge=0, le=604800)
    no_way_back: bool = False
    expires_in_s: int = Field(3600, ge=1, le=604800)

    _once_each = model_validator(mode="after")(once_each)


def connect():
    """Tried twice, as nothing has been asked of the database yet. A query
    that fails later isn't repeated: it may have been done."""
    password = Path(os.environ.get("SECRETS_DIR", "/run/secrets")) / "db-password"
    for attempt in (1, 2):
        try:
            return psycopg.connect(host=os.environ.get("DB_HOST", "db"), dbname="demo", user="demo_web",
                                   password=password.read_text().strip(), row_factory=dict_row, connect_timeout=3)
        except psycopg.OperationalError as e:
            log.warning("no connection to the database, attempt %d of 2: %s", attempt, e)
            if attempt == 2:
                raise
            time.sleep(0.2)


@contextmanager
def database():
    with connect() as db:       # one for each request: enough for a demo
        yield db


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def password_ok(password: str, stored: str) -> bool:
    _, salt, want = stored.split("$")
    got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**15, r=8, p=1, maxmem=2**26)
    return hmac.compare_digest(got, bytes.fromhex(want))


NOBODY = "scrypt$" + "00" * 16 + "$" + "00" * 64      # as slow as a real one, and never right


class Attempts:
    """At most `most` failed sign-ins a minute, for everybody together."""

    def __init__(self, most: int = 10):
        self.most, self.failed, self.lock = most, [], threading.Lock()

    def allowed(self) -> bool:
        with self.lock:
            self.failed = [t for t in self.failed if t > time.monotonic() - 60]
            return len(self.failed) < self.most

    def fail(self) -> None:
        with self.lock:
            self.failed.append(time.monotonic())


class Refusals:
    """What the database's limits refused is in the audit, but once a minute for each operator and kind of limit: it is kept for
    ever, and whoever tries again and again mustn't fill it. Of the limit `by_operator`, the database makes an alarm. So it isn't
    left out because the same operator met a device's limit just before."""

    def __init__(self):
        self.noted, self.lock = {}, threading.Lock()

    def refused(self, who: dict, serial: str | None, why: str, limit: str = "to_device") -> HTTPException:
        with self.lock:
            new = self.noted.get((who["name"], limit), float("-inf")) < time.monotonic() - 60
            if new:
                self.noted[who["name"], limit] = time.monotonic()
        if new:
            with database() as db:      # another one: what was refused is rolled back
                db.execute("INSERT INTO platform.audit (actor, action, serial, detail) VALUES (%s, 'too_many_refused', %s, %s)",
                           (who["name"], serial, Jsonb({"why": why, "limit": limit})))
        return HTTPException(429, why)

    @contextmanager
    def limited(self, who: dict, serial: str | None = None):
        """Around the transaction that sends something down (db/schema.sql, platform.sending_limit)."""
        try:
            yield
        except psycopg.errors.RaiseException as e:
            raise self.refused(who, serial, e.diag.message_primary, e.diag.constraint_name) from None


def signed_in(request: Request) -> dict:
    token = request.cookies.get("session", "")
    with database() as db:
        who = db.execute("SELECT o.name, o.can_operate, o.can_release, o.can_maintain, s.csrf, "
                         "s.expires_at FROM platform.session s "
                         "JOIN platform.operator o ON o.name = s.operator WHERE s.token_hash = %s AND s.expires_at > now()",
                         (token_hash(token),)).fetchone()
    if who is None:
        raise HTTPException(401, "Sign in first")
    if request.method != "GET" and not hmac.compare_digest(
            request.headers.get("x-csrf-token", "").encode(), who["csrf"].encode()):
        raise HTTPException(403, "The X-CSRF-Token header is missing or wrong")
    return who


Who = Annotated[dict, Depends(signed_in)]


def may(who: dict, what: str) -> None:
    if not who[f"can_{what}"]:
        raise HTTPException(403, f"{who['name']} doesn't have the authority to {what}")


def gateway_of(db, site: str) -> str:
    row = db.execute("SELECT serial::text FROM platform.device WHERE site = %s AND gateway ORDER BY serial LIMIT 1",
                     (site,)).fetchone()
    if row is None:
        raise HTTPException(404, "No such site, or it has no gateway")
    return row["serial"]


def the_device(db, serial: str) -> None:
    if db.execute("SELECT 1 FROM platform.device WHERE serial = %s", (serial,)).fetchone() is None:
        raise HTTPException(404, "No such device")


def the_fleet(db) -> dict:
    return db.execute(FLEET).fetchone() or {"held": False, "last": None, "untold": 0}


def as_json(content: bytes | None) -> dict | None:
    """A configuration's CBOR, for people: bytes in hex."""
    def plain(v):
        if isinstance(v, bytes):
            return v.hex()
        if isinstance(v, dict):
            return {k: plain(x) for k, x in v.items()}
        return [plain(x) for x in v] if isinstance(v, list) else v
    return None if content is None else plain(dcbor.decode(content))


def ask(db, kind: str, serial: str, args: dict, who: dict) -> dict:
    the_device(db, serial)
    row = db.execute("INSERT INTO platform.request (kind, serial, args, requested_by) VALUES (%s, %s, %s, %s) "
                     "RETURNING id", (kind, serial, Jsonb(args), who["name"])).fetchone()
    return get_request(db, row["id"])


def get_request(db, ident: int) -> dict:
    row = db.execute("SELECT id, kind, serial, requested_by, requested_at, state, result FROM platform.request "
                     "WHERE id = %s", (ident,)).fetchone()
    if row is None:
        raise HTTPException(404, "No such request")
    return row


DEVICE = ("SELECT d.serial, d.expected, d.access, d.access_reason, d.access_at, d.online, d.seen_at, d.health, "
          "(SELECT left(r.body->'app'->>'version', 32) FROM platform.registration r WHERE r.id = d.registration) AS version, "
          "(SELECT left(r.body->'platform'->>'model', 64) FROM platform.registration r WHERE r.id = d.registration) AS model, "
          "d.site, d.gateway, (SELECT r.via FROM platform.registration r WHERE r.id = d.registration) AS via, "
          "(SELECT count(*) FROM platform.alarm a WHERE a.serial = d.serial AND a.closed_at IS NULL) AS alarms "
          "FROM platform.device d ")
COMMAND = "id, body, created_by, created_at, expires_at, state, attempts, answer, answered_at"
ORDER = ("id, kind, version, rollout, created_by, created_at, expires_at, state, attempts, sent_at, finished_at, "
         "again_for")
ROLLOUT = ("SELECT r.id, r.version, r.no_way_back, r.first, r.at_once, extract(epoch FROM r.wait)::int AS wait_s, "
           "CASE WHEN r.state = 'watching' THEN r.watched_from + r.wait END AS watch_until, r.created_by, r.created_at, "
           "r.run_by, r.state, r.why, r.finished_at, (SELECT json_agg(json_build_object('serial', p.serial, 'passed', p.passed, "
           "'order', (SELECT o.state FROM platform.maintenance_order o WHERE o.rollout = r.id AND o.serial = p.serial "
           "ORDER BY o.created_at DESC LIMIT 1)) ORDER BY p.position) FROM platform.rollout_device p WHERE p.rollout = r.id) "
           "AS devices FROM platform.rollout r ")
BATCH = ("SELECT b.id, b.action, b.reason, b.per_second, b.created_by, b.created_at, b.state, b.ended_by, b.finished_at, "
         "(SELECT json_agg(json_build_object('serial', p.serial, 'state', p.state, 'result', p.result) ORDER BY p.position) "
         "FROM platform.batch_device p WHERE p.batch = b.id) AS devices FROM platform.batch b ")
BY_STORE_HASH = h(dcbor.encode(BY_STORE))
# When a site is live, and whether its store has said that it knows: of a site `s`, its gateway `g` and its state `t`.
LIVE = ("CASE WHEN s.live_until > now() THEN s.live_until END AS live_until, "
        "(s.live_until > now() AND EXISTS (SELECT 1 FROM platform.config_domain r WHERE r.serial = g.serial "
        "AND r.domain = 'readings' AND t.body->>'readings' = encode(r.desired_hash, 'hex'))) IS TRUE AS live, ")
# Each site with its gateway, and what that said last. What is at its door is a device of ours, or nobody we know.
SITES = ("SELECT s.name, g.serial AS gateway, t.received_at AS heard_at, s.by_store AS wants_store, "
         f"{LIVE}"
         "(t.body ? 'store' AND t.body->>'readings' IS NOT NULL AND EXISTS (SELECT 1 FROM platform.config_domain f "
         "WHERE f.serial = g.serial AND f.domain = 'fwd' AND f.status = 'ok' AND f.desired_hash = %(by_store)s)) "
         "IS TRUE AS by_store, "
         "(t.body->>'list' IS NOT NULL AND t.body->>'list' = encode(c.desired_hash, 'hex')) AS uses_our_list, "
         "(t.body->'devices'->>'connected')::bigint AS connected, coalesce((SELECT json_agg(json_build_object("
         "'serial', r.o->>'serial', 'known', d.serial IS NOT NULL, 'site', d.site, "
         "'first_at', t.received_at - (r.o->>'since_s')::float8 * interval '1 second', "
         "'last_at', t.received_at - (r.o->>'last_s')::float8 * interval '1 second') ORDER BY r.n) "
         "FROM jsonb_array_elements(t.body->'devices'->'refused') WITH ORDINALITY r(o, n) "
         "LEFT JOIN platform.device d ON d.serial::text = r.o->>'serial'), '[]') AS refused, "
         "coalesce((t.body->'devices'->>'refused_more')::bigint, 0) AS refused_more, "
         "coalesce((SELECT json_agg(json_build_object('serial', a.o->>'serial', 'last_at', "
         "t.received_at - (a.o->>'last_s')::float8 * interval '1 second') ORDER BY a.n) "
         "FROM jsonb_array_elements(t.body->'devices'->'away') WITH ORDINALITY a(o, n)), '[]') AS away, "
         "coalesce((t.body->'devices'->>'away_more')::bigint, 0) AS away_more, "
         "CASE WHEN t.body->'devices' ? 'denied' THEN jsonb_build_object('count', t.body->'devices'->'denied'->'count', "
         "'last', coalesce(t.body->'devices'->'denied'->'last', '[]')) END AS denied, "
         "(t.body->'store') - 'store' AS store, "       # without its name, which says nothing to a person
         "(SELECT count(*) FROM telemetry.site_reading r WHERE r.gateway = g.serial::text AND r.apart IS NOT NULL) AS apart "
         "FROM platform.site s LEFT JOIN platform.device g ON g.site = s.name AND g.gateway "
         "LEFT JOIN platform.site_state t ON t.gateway = g.serial "
         "LEFT JOIN platform.config_domain c ON c.serial = g.serial AND c.domain = 'site' ")
# `untold`: connected devices that don't know of it yet. The broker refuses them.
FLEET = ("SELECT f.lifted_at IS NULL AS held, json_build_object('id', f.id, 'reason', f.reason, 'held_by', f.held_by, "
         "'held_at', f.held_at, 'counts', f.lifted_at IS NULL AND f.counts_from <= now(), 'lifted_by', f.lifted_by, "
         "'lift_reason', f.lift_reason, 'lifted_at', f.lifted_at, 'restored_at', f.restored_at) AS last, "
         "CASE WHEN f.lifted_at IS NULL THEN (SELECT count(*) FROM platform.device d JOIN platform.registration r "
         "ON r.id = d.registration WHERE d.online AND d.access = 'released' AND r.answer = 'stored') ELSE 0 END AS untold "
         "FROM platform.fleet_hold f ORDER BY f.id DESC LIMIT 1")
ALARM = "id, serial, kind, detail, count, opened_at, last_at, closed_at, closed_by"


def app() -> FastAPI:
    api = FastAPI(title="lean-iot-cloud-demo", docs_url=None, redoc_url=None, openapi_url=None)
    attempts, refusals = Attempts(), Refusals()

    @api.middleware("http")
    async def headers(request: Request, call_next):
        r = await call_next(request)
        r.headers["Content-Security-Policy"] = "default-src 'none'; script-src 'self'; style-src 'self'; " \
            "connect-src 'self'; img-src 'self' data:; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["Referrer-Policy"] = "no-referrer"
        r.headers["Cache-Control"] = "no-store"
        return r

    @api.exception_handler(HTTPException)
    async def refused(_request, e: HTTPException):
        return JSONResponse({"error": e.detail}, e.status_code)

    @api.exception_handler(RequestValidationError)
    async def invalid(_request, e: RequestValidationError):
        first = e.errors()[0]
        return JSONResponse({"error": f"{'.'.join(map(str, first['loc'][1:]))}: {first['msg']}"}, 422)

    @api.exception_handler(psycopg.OperationalError)
    async def no_database(request: Request, e: psycopg.OperationalError):
        log.warning("%s answered 503: %s: %s", request.method, type(e).__name__, e)
        return JSONResponse({"error": "The database doesn't answer"}, 503)

    v = "/api/v1"

    @api.post(f"{v}/session")
    def sign_in(body: SignIn, response: Response) -> dict:
        if not attempts.allowed():
            raise HTTPException(429, "Too many failed attempts. Wait a minute")
        with database() as db:
            row = db.execute("SELECT * FROM platform.operator WHERE name = %s", (body.name,)).fetchone()
            if not password_ok(body.password, row["password_hash"] if row else NOBODY):
                attempts.fail()
                db.execute("INSERT INTO platform.audit (actor, action) VALUES ('web', 'sign_in_failed')")
                db.commit()
                raise HTTPException(401, "The name or the password is wrong")
            token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            expires = dt.datetime.now(dt.UTC) + dt.timedelta(hours=SESSION_HOURS)
            db.execute("DELETE FROM platform.session WHERE expires_at < now()")
            db.execute("INSERT INTO platform.session VALUES (%s, %s, %s, %s)", (token_hash(token), body.name, csrf, expires))
            db.execute("INSERT INTO platform.audit (actor, action) VALUES (%s, 'signed_in')", (body.name,))
        # Not `secure`: the demo is plain HTTP on this computer only.
        response.set_cookie("session", token, max_age=SESSION_HOURS * 3600, httponly=True, samesite="strict")
        return {"name": body.name, "can_operate": row["can_operate"], "can_release": row["can_release"],
                "can_maintain": row["can_maintain"],                 "csrf": csrf, "expires_at": expires}

    @api.get(f"{v}/session")
    def who_am_i(who: Who) -> dict:
        return who

    @api.delete(f"{v}/session", status_code=204)
    def sign_out(who: Who, request: Request, response: Response) -> None:
        with database() as db:
            db.execute("DELETE FROM platform.session WHERE token_hash = %s", (token_hash(request.cookies["session"]),))
        response.delete_cookie("session")

    @api.get(f"{v}/devices")
    def list_devices(who: Who, access: Literal["limited", "released", "blocked"] | None = None,
                     site: Annotated[str | None, Query(max_length=64)] = None,
                     after: Annotated[str, Query(max_length=64)] = "", limit: Limit = 50) -> list[dict]:
        with database() as db:
            return db.execute(DEVICE + "WHERE d.serial > %s AND (%s::text IS NULL OR d.access::text = %s) "
                              "AND (%s::text IS NULL OR d.site::text = %s) ORDER BY d.serial LIMIT %s",
                              (after, access, access, site, site, limit)).fetchall()

    @api.get(f"{v}/sites")
    def list_sites(who: Who, limit: Limit = 50) -> list[dict]:
        with database() as db:
            return db.execute(SITES + "ORDER BY s.name, g.serial LIMIT %(most)s",
                              {"most": limit, "by_store": BY_STORE_HASH}).fetchall()

    @api.put(f"{v}/sites/{{name}}/readings", status_code=202)
    def readings_come(who: Who, name: Serial, body: Readings) -> dict:
        may(who, "operate")
        with database() as db:
            return ask(db, "readings", gateway_of(db, name), {"by_store": body.by_store, "reason": body.reason}, who)

    @api.put(f"{v}/sites/{{name}}/live", status_code=202)
    def live(who: Who, name: Serial, body: Live) -> dict:
        may(who, "operate")
        with database() as db:
            gateway = gateway_of(db, name)
        # A change of the gateway's configuration, so it counts as one (db/schema.sql, platform.check_changes).
        with refusals.limited(who, gateway), database() as db:
            return ask(db, "live", gateway, {"domain": "readings", "minutes": body.minutes}, who)

    @api.get(f"{v}/devices/{{serial}}")
    def get_device(who: Who, serial: Serial) -> dict:
        with database() as db:
            device = db.execute(DEVICE + "WHERE d.serial = %s", (serial,)).fetchone()
            if device is None:
                raise HTTPException(404, "No such device")
            device["registration"] = db.execute(
                "SELECT r.req, r.body, r.received_at, r.answer, r.answered_at FROM platform.registration r "
                "JOIN platform.device d ON d.registration = r.id WHERE d.serial = %s", (serial,)).fetchone()
            live = db.execute(f"SELECT {LIVE} s.name FROM platform.site s "
                              "JOIN platform.device g ON g.site = s.name AND g.gateway "
                              "LEFT JOIN platform.site_state t ON t.gateway = g.serial "
                              "WHERE s.name = %s ORDER BY g.serial LIMIT 1",
                              (device["site"],)).fetchone() or {"live_until": None, "live": False}
            device |= {k: live[k] for k in ("live_until", "live")}
        return device

    @api.post(f"{v}/devices/{{serial}}/access", status_code=202)
    def change_access(who: Who, serial: Serial, body: AccessChange) -> dict:
        may(who, "operate" if body.action == "hold" else "release")
        with database() as db:
            return ask(db, body.action, serial, {"reason": body.reason}, who)

    @api.put(f"{v}/devices/{{serial}}/site", status_code=202)
    def move(who: Who, serial: Serial, body: Move) -> dict:
        may(who, "release")
        with database() as db:
            return ask(db, "move", serial, {"site": body.site, "reason": body.reason}, who)

    @api.get(f"{v}/requests/{{ident}}")
    def request_(who: Who, ident: Ident) -> dict:
        with database() as db:
            return get_request(db, ident)

    @api.get(f"{v}/devices/{{serial}}/commands")
    def list_commands(who: Who, serial: Serial, limit: Limit = 50) -> list[dict]:
        with database() as db:
            the_device(db, serial)
            return db.execute(f"SELECT {COMMAND} FROM platform.command WHERE serial = %s "
                              "ORDER BY created_at DESC LIMIT %s", (serial, limit)).fetchall()

    @api.post(f"{v}/devices/{{serial}}/commands", status_code=202)
    def send_command(who: Who, serial: Serial, body: NewCommand) -> dict:
        may(who, "operate")
        command = {"do": body.do} | ({} if body.on is None else {"on": body.on})
        with refusals.limited(who, serial), database() as db:
            the_device(db, serial)
            row = db.execute("INSERT INTO platform.command (serial, body, created_by, expires_at) VALUES "
                             f"(%s, %s, %s, now() + make_interval(secs => %s)) RETURNING {COMMAND}",
                             (serial, Jsonb(command), who["name"], body.expires_in_s)).fetchone()
            db.execute("INSERT INTO platform.audit (actor, action, serial, detail) VALUES (%s, 'command', %s, %s)",
                       (who["name"], serial, Jsonb({"id": str(row["id"]), **command})))
            return row

    @api.get(f"{v}/devices/{{serial}}/orders")
    def list_orders(who: Who, serial: Serial, limit: Limit = 50) -> list[dict]:
        with database() as db:
            the_device(db, serial)
            return db.execute(f"SELECT {ORDER} FROM platform.maintenance_order WHERE serial = %s "
                              "ORDER BY created_at DESC LIMIT %s", (serial, limit)).fetchall()

    @api.post(f"{v}/devices/{{serial}}/orders", status_code=202)
    def order(who: Who, serial: Serial, body: NewOrder) -> dict:
        may(who, "maintain")
        with refusals.limited(who, serial), database() as db:
            the_device(db, serial)
            try:
                row = db.execute("INSERT INTO platform.maintenance_order (kind, serial, created_by, expires_at) "
                                 f"VALUES (%s, %s, %s, now() + make_interval(secs => %s)) RETURNING {ORDER}",
                                 (body.op, serial, who["name"], body.expires_in_s)).fetchone()
            except psycopg.errors.UniqueViolation:
                raise HTTPException(409, "The device has an order already. Wait until that is over") from None
            db.execute("INSERT INTO platform.audit (actor, action, serial, detail) VALUES (%s, %s, %s, %s)",
                       (who["name"], f"{body.op}_ordered", serial, Jsonb({"order": row["id"].hex})))
            return row

    @api.get(f"{v}/fleet")
    def get_fleet(who: Who) -> dict:
        with database() as db:
            return the_fleet(db)

    # These two count as soon as they are written, whether or not the worker is there. The database puts them in the audit.
    @api.post(f"{v}/fleet/hold")
    def hold_fleet(who: Who, body: HoldFleet) -> dict:
        may(who, "operate")
        with database() as db:
            if db.execute("INSERT INTO platform.fleet_hold (reason, held_by) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                          (body.reason, who["name"])).rowcount == 0:
                raise HTTPException(409, "The whole fleet is held already")
            return the_fleet(db)

    @api.post(f"{v}/fleet/lift")
    def lift_fleet(who: Who, body: LiftFleet) -> dict:
        may(who, "release")
        with database() as db:
            if db.execute("UPDATE platform.fleet_hold SET lifted_by = %s, lift_reason = %s, per_second = %s "
                          "WHERE id = %s AND lifted_at IS NULL",
                          (who["name"], body.reason, body.per_second, body.hold)).rowcount == 0:
                raise HTTPException(409, "The fleet is held by another hold since. Look again" if the_fleet(db)["held"]
                                    else "The fleet isn't held")
            return the_fleet(db)

    @api.get(f"{v}/batches")
    def list_batches(who: Who, limit: Limit = 50) -> list[dict]:
        with database() as db:
            return db.execute(BATCH + "ORDER BY b.id DESC LIMIT %s", (limit,)).fetchall()

    @api.post(f"{v}/batches", status_code=202)
    def change_many(who: Who, body: NewBatch) -> dict:
        may(who, "operate" if body.action == "hold" else "release")
        with database() as db:
            for serial in body.devices:
                the_device(db, serial)
            ident = db.execute("INSERT INTO platform.batch (action, reason, per_second, created_by) VALUES (%s, %s, %s, %s) "
                               "RETURNING id", (body.action, body.reason, body.per_second, who["name"])).fetchone()["id"]
            for n, serial in enumerate(body.devices):
                db.execute("INSERT INTO platform.batch_device (batch, serial, position) VALUES (%s, %s, %s)", (ident, serial, n))
            db.execute("INSERT INTO platform.audit (actor, action, detail) VALUES (%s, 'batch_ordered', %s)",
                       (who["name"], Jsonb({"batch": ident, **body.model_dump()})))
            return db.execute(BATCH + "WHERE b.id = %s", (ident,)).fetchone()

    @api.post(f"{v}/batches/{{ident}}/end", status_code=202)
    def end_batch(who: Who, ident: Ident) -> dict:
        may(who, "release")
        with database() as db:
            row = db.execute(BATCH + "WHERE b.id = %s", (ident,)).fetchone()
            if row is None:
                raise HTTPException(404, "No such batch")
            if row["action"] in ("hold", "block"):
                raise HTTPException(409, "It counts for all its devices already. To undo it, release them or let them in again")
            if row["finished_at"] or row["ended_by"]:
                raise HTTPException(409, "It is over already")
            db.execute("UPDATE platform.batch SET ended_by = %s WHERE id = %s AND finished_at IS NULL", (who["name"], ident))
            return db.execute(BATCH + "WHERE b.id = %s", (ident,)).fetchone()

    @api.get(f"{v}/rollouts")
    def list_rollouts(who: Who, limit: Limit = 50) -> list[dict]:
        with database() as db:
            return db.execute(ROLLOUT + "ORDER BY r.id DESC LIMIT %s", (limit,)).fetchall()

    @api.post(f"{v}/rollouts", status_code=202)
    def roll_out(who: Who, body: NewRollout) -> dict:
        may(who, "maintain")
        with refusals.limited(who), database() as db:
            for serial in body.devices:
                the_device(db, serial)
                fits(db, serial, body.version)
                # Counted again when its turn comes. But better said now than when half of the others have it.
                too_many = db.execute("SELECT platform.too_many_for(%s, 'update') AS why", (serial,)).fetchone()["why"]
                if too_many:
                    raise refusals.refused(who, serial, too_many)
                shuts_out = db.execute("SELECT platform.shuts_out(%s, %s) AS so", (serial, body.version)).fetchone()["so"]
                if shuts_out and not body.no_way_back:
                    raise HTTPException(409, f"{body.version} shuts the version of {serial} out for good: there is no way back. "
                                             "Say that you mean it")
            ident = db.execute("INSERT INTO platform.rollout (version, no_way_back, first, at_once, wait, order_lasts, "
                               "created_by, run_by) VALUES (%s, %s, %s, %s, make_interval(secs => %s), "
                               "make_interval(secs => %s), %s, %s) RETURNING id",
                               (body.version, body.no_way_back, body.first, body.at_once, body.wait_s, body.expires_in_s,
                                who["name"], who["name"])).fetchone()["id"]
            for n, serial in enumerate(body.devices):
                db.execute("INSERT INTO platform.rollout_device (rollout, serial, position) VALUES (%s, %s, %s)",
                           (ident, serial, n))
            db.execute("INSERT INTO platform.audit (actor, action, detail) VALUES (%s, 'rollout_ordered', %s)",
                       (who["name"], Jsonb({"rollout": ident, **body.model_dump()})))
            return db.execute(ROLLOUT + "WHERE r.id = %s", (ident,)).fetchone()

    def decide(who: dict, ident: int, decision: str) -> dict:
        may(who, "maintain")
        with database() as db:
            row = db.execute(ROLLOUT + "WHERE r.id = %s", (ident,)).fetchone()
            if row is None:
                raise HTTPException(404, "No such rollout")
            if row["state"] not in (("stopped",) if decision == "continue" else ("first", "watching", "rest", "stopped")):
                raise HTTPException(409, "It hasn't stopped" if decision == "continue" else "It is over already")
            db.execute("INSERT INTO platform.rollout_decision (rollout, decision, decided_by) VALUES (%s, %s, %s)",
                       (ident, decision, who["name"]))
            return row

    @api.post(f"{v}/rollouts/{{ident}}/continue", status_code=202)
    def continue_rollout(who: Who, ident: Ident) -> dict:
        return decide(who, ident, "continue")

    @api.post(f"{v}/rollouts/{{ident}}/end", status_code=202)
    def end_rollout(who: Who, ident: Ident) -> dict:
        return decide(who, ident, "end")

    @api.get(f"{v}/devices/{{serial}}/config")
    def get_config(who: Who, serial: Serial) -> list[dict]:
        with database() as db:
            the_device(db, serial)
            out = []
            for r in db.execute("SELECT * FROM platform.config_domain WHERE serial = %s ORDER BY domain", (serial,)):
                view = from_json(r["reported"]) if r["reported"] else None
                out.append({"domain": r["domain"], "status": r["status"], "schema": view and view["schema"],
                            "reported": view and [view["n"], view["e"]],
                            "content": view and as_json(content(db, r["domain"], view["schema"], view["content"])),
                            "desired": as_json(content(db, r["domain"], r["desired_schema"], r["desired_hash"])),
                            "waits_since": r["waits_since"]})
            return out

    @api.put(f"{v}/devices/{{serial}}/config/{{domain}}", status_code=202)
    def configure(who: Who, serial: Serial, domain: Domain, body: Configure) -> dict:
        may(who, "operate")
        with refusals.limited(who, serial), database() as db:
            return ask(db, "configure", serial, {"domain": domain, "schema": body.schema_, "content": body.content}, who)

    @api.post(f"{v}/devices/{{serial}}/config/{{domain}}/resolve", status_code=202)
    def resolve(who: Who, serial: Serial, domain: Domain, body: Resolve) -> dict:
        may(who, "operate")
        args = {"domain": domain, "how": body.how, "reported": body.reported}
        with refusals.limited(who, serial), database() as db:
            return ask(db, "resolve", serial, args | ({"content": body.content} if body.how == "replace" else {}), who)

    @api.get(f"{v}/devices/{{serial}}/telemetry")
    def telemetry(who: Who, serial: Serial, name: Annotated[str, Query(max_length=32)],
                  minutes: Annotated[int, Query(ge=1, le=10080)] = 60,
                  points: Annotated[int, Query(ge=1, le=1000)] = 300) -> dict:
        with database() as db:
            the_device(db, serial)
            since = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=minutes)
            names = [r["name"] for r in db.execute("SELECT DISTINCT name FROM telemetry.reading WHERE serial = %s "
                                                   "AND at > %s ORDER BY name", (serial, since))]
            # The newest reading of each of at most `points` equal spans.
            rows = db.execute("SELECT DISTINCT ON (span) at, value, floor(extract(epoch FROM at) / %s) AS span "
                              "FROM telemetry.reading WHERE serial = %s AND name = %s AND at > %s "
                              "ORDER BY span DESC, at DESC LIMIT %s",
                              (minutes * 60 / points, serial, name, since, points)).fetchall()
        return {"name": name, "names": names, "points": [[r["at"], r["value"]] for r in reversed(rows)]}

    @api.get(f"{v}/restarts")
    def list_restarts(who: Who, limit: Limit = 50) -> list[dict]:
        with database() as db:
            return db.execute("SELECT reason, version, sum(n)::int AS restarts, count(DISTINCT serial)::int AS devices, "
                              "reason = ANY(%s) AS faulty FROM platform.restart WHERE at > now() - interval '1 day' "
                              "GROUP BY reason, version ORDER BY faulty DESC, restarts DESC, version, reason LIMIT %s",
                              (FAULTY, limit)).fetchall()

    @api.get(f"{v}/devices/{{serial}}/health-reports")
    def list_health_reports(who: Who, serial: Serial, limit: Limit = 20) -> list[dict]:
        with database() as db:
            the_device(db, serial)
            rows = db.execute("SELECT received_at, body FROM telemetry.health_report WHERE serial = %s "
                              "ORDER BY id DESC LIMIT %s", (serial, limit + 1)).fetchall()
        reports = [(r["received_at"], r["body"]) for r in rows]
        return [{"received_at": new[0], "body": new[1], **since(old, new)}
                for new, old in itertools.zip_longest(reports, reports[1:])][:limit]

    @api.get(f"{v}/releases")
    def list_releases(who: Who, limit: Limit = 50) -> list[dict]:
        with database() as db:
            return db.execute(
                "SELECT version, added_at, counter, counter > (SELECT coalesce(max(o.counter), 0) "
                "FROM platform.release o WHERE string_to_array(o.version, '.')::int[] < string_to_array(r.version, '.')::int[]) "
                "AS shuts_out_older, (SELECT json_agg(json_build_object('model', model, 'place', place, 'size', size, 'sha256', "
                "encode(sha256, 'hex')) ORDER BY model, place) "
                "FROM platform.release_file f WHERE f.version = r.version) AS files "
                "FROM platform.release r ORDER BY string_to_array(version, '.')::int[] DESC LIMIT %s", (limit,)).fetchall()

    @api.get(f"{v}/cas")
    def list_cas(who: Who) -> list[dict]:
        with database() as db:
            return db.execute(
                "SELECT encode(c.sha256, 'hex') AS sha256, c.name, c.serves, c.stolen_at, (SELECT json_build_object("
                "'yes', count(*) FILTER (WHERE trusts = 'yes'), 'no', count(*) FILTER (WHERE trusts = 'no'), "
                "'unknown', count(*) FILTER (WHERE trusts = 'unknown')) FROM platform.device_ca t "
                "WHERE t.sha256 = c.sha256) AS devices "
                "FROM platform.ca c ORDER BY c.serves DESC, c.name").fetchall()

    @api.get(f"{v}/cas/{{sha256}}/devices")
    def list_who_trusts(who: Who, sha256: Annotated[str, InPath(pattern="^[0-9a-f]{64}$")],
                        trusts: Literal["yes", "no", "unknown"] | None = None,
                        after: Annotated[str, Query(max_length=64)] = "", limit: Limit = 50) -> list[dict]:
        with database() as db:
            if db.execute("SELECT 1 FROM platform.ca WHERE sha256 = %s", (bytes.fromhex(sha256),)).fetchone() is None:
                raise HTTPException(404, "No such CA")
            return db.execute(
                "SELECT t.serial, t.trusts, left(r.body->'app'->>'version', 32) AS version, d.online, d.seen_at "
                "FROM platform.device_ca t JOIN platform.device d ON d.serial = t.serial "
                "LEFT JOIN platform.registration r ON r.id = d.registration WHERE t.sha256 = %s AND t.serial > %s "
                "AND (%s::text IS NULL OR t.trusts = %s) ORDER BY t.serial LIMIT %s",
                (bytes.fromhex(sha256), after, trusts, trusts, limit)).fetchall()

    @api.get(f"{v}/alarms")
    def list_alarms(who: Who, all: bool = False, limit: Limit = 50) -> list[dict]:
        with database() as db:
            return db.execute(f"SELECT {ALARM} FROM platform.alarm WHERE %s OR closed_at IS NULL "
                              "ORDER BY last_at DESC LIMIT %s", (all, limit)).fetchall()

    @api.post(f"{v}/alarms/{{ident}}/close")
    def close_alarm(who: Who, ident: Ident) -> dict:
        may(who, "operate")
        with database() as db:
            db.execute("UPDATE platform.alarm SET closed_at = now(), closed_by = %s WHERE id = %s AND closed_at IS NULL",
                       (who["name"], ident))
            row = db.execute(f"SELECT {ALARM} FROM platform.alarm WHERE id = %s", (ident,)).fetchone()
            if row is None:
                raise HTTPException(404, "No such alarm")
            db.execute("INSERT INTO platform.audit (actor, action, serial, detail) VALUES (%s, 'alarm_closed', %s, %s)",
                       (who["name"], row["serial"], Jsonb({"kind": row["kind"], "id": ident})))
            return row

    @api.get(f"{v}/audit")
    def list_audit(who: Who, serial: Annotated[str | None, Query(max_length=64)] = None,
                   before: Annotated[int | None, Query(ge=1, le=2**62)] = None, limit: Limit = 50) -> list[dict]:
        with database() as db:
            return db.execute("SELECT id, at, actor, action, serial, detail FROM platform.audit "
                              "WHERE (%s::text IS NULL OR serial = %s) AND (%s::bigint IS NULL OR id < %s) "
                              "ORDER BY id DESC LIMIT %s", (serial, serial, before, before, limit)).fetchall()

    @api.get(f"{v}/health")
    def health() -> JSONResponse:
        state = {"database": False, "worker": False, "broker": False}
        try:
            with database() as db:
                state["database"] = True
                w = db.execute("SELECT beat_at > now() - interval '10 seconds' AS lately, broker FROM platform.worker").fetchone()
                state["worker"] = bool(w and w["lately"])
                state["broker"] = bool(w and w["lately"] and w["broker"])
        except psycopg.Error:
            pass
        ok = all(state.values())
        return JSONResponse({"ok": ok, **state}, 200 if ok else 503)

    @api.get("/")
    def page() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @api.get("/production.md")
    def production() -> FileResponse:
        return FileResponse(STATIC.parents[1] / "docs/production.md", media_type="text/plain; charset=utf-8")

    api.mount("/static", StaticFiles(directory=STATIC))
    return api


def fits(db, serial: str, version: str) -> None:
    """Whether the device can take this release. It decides itself in the
    end; this tells the operator at once."""
    models = [r["model"] for r in db.execute("SELECT DISTINCT model FROM platform.release_file WHERE version = %s ORDER BY model",
                                             (version,)).fetchall()]
    if not models:
        raise HTTPException(409, "There is no such release")
    device = db.execute("SELECT r.body->'platform'->>'model' AS model, r.body->'app'->>'version' AS version "
                        "FROM platform.registration r JOIN platform.device d ON d.registration = r.id "
                        "WHERE d.serial = %s", (serial,)).fetchone()
    if device is None or device["model"] not in models:
        raise HTTPException(409, f"This release is for {' and '.join(models)}, and {serial} hasn't said that it is one")
    if VERSION.fullmatch(device["version"] or "") and number(version) <= number(device["version"]):
        raise HTTPException(409, f"{serial} runs {device['version']}, and takes only a newer one")


def content(db, domain: str, schema: int | None, hash_: bytes | None) -> bytes | None:
    if hash_ is None:
        return None
    if hash_ == hashlib.sha256(b"\xa0").digest()[:16]:      # the empty map
        return b"\xa0"
    row = db.execute("SELECT bytes FROM platform.config_content WHERE (domain, schema, hash) = (%s, %s, %s)",
                     (domain, schema, hash_)).fetchone()
    return row and row["bytes"]
