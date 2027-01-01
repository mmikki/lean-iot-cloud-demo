"""The tests' view of a running installation of the demo: the API as both
operators, the database as its administrator, and as many devices as wanted,
with certificates signed by the demo factory's own CA."""

import http.cookiejar
import json
import secrets
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import psycopg
import pytest
import yaml
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography import x509
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "device"), str(ROOT / "recon")]
from factory import certificate  # noqa: E402
from model_device import ModelDevice, tls_context  # noqa: E402

MADE = json.loads(Path("/run/setup/setup.json").read_text())
CA, SECOND_CA = Path("/run/ca"), Path("/run/second-ca")
SPEC = yaml.safe_load((ROOT / "api/openapi.yaml").read_text())


def until(what, timeout=10.0, every=0.1):
    """What `what` returns, once it is true."""
    end = time.monotonic() + timeout
    while not (got := what()):
        assert time.monotonic() < end, "it didn't happen in time"
        time.sleep(every)
    return got


class Api:
    """The API, and a check of every answer against api/openapi.yaml."""

    def __init__(self, name=None, base="http://web:8080"):
        self.base, self.csrf = base, ""
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        if name:
            status, body = self("POST", "/session", {"name": name, "password": MADE["operators"][name]["password"]})
            assert status == 200
            self.csrf = body["csrf"]

    def __call__(self, method, path, body=None, headers=None):
        r = urllib.request.Request(self.base + "/api/v1" + path, method=method,
                                   data=None if body is None else json.dumps(body).encode(),
                                   headers={"Content-Type": "application/json", "X-CSRF-Token": self.csrf, **(headers or {})})
        try:
            with self.opener.open(r, timeout=10) as answer:
                status, raw = answer.status, answer.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        got = json.loads(raw) if raw else None
        conforms(method, path.split("?")[0], status, got)
        return status, got

    def ask(self, method, path, body):
        """A request to the worker, followed to its end."""
        status, r = self(method, path, body)
        assert status == 202, r
        r = until(lambda: (q := self("GET", f"/requests/{r['id']}")[1])["state"] != "waiting" and q)
        return r["state"], r["result"]


def conforms(method, path, status, body):
    parts = path.strip("/").split("/")
    for template, operations in SPEC["paths"].items():
        t = template.strip("/").split("/")
        if len(t) == len(parts) and method.lower() in operations \
                and all(a == b or a.startswith("{") for a, b in zip(t, parts, strict=True)):
            responses = operations[method.lower()]["responses"]
            break
    else:
        raise AssertionError(f"{method} {path} isn't in the contract")
    assert str(status) in responses, f"{method} {path} answered {status}, which isn't in the contract: {body}"
    response = responses[str(status)]
    if "$ref" in response:
        response = SPEC["components"]["responses"][response["$ref"].rsplit("/", 1)[1]]
    if "content" in response:
        schema = {**response["content"]["application/json"]["schema"], "components": SPEC["components"]}
        Draft202012Validator(schema).validate(body)


class Cloud:
    def __init__(self):
        self.operator, self.releaser, self.maintainer = (Api(n) for n in ("operator", "releaser", "maintainer"))
        self.db = psycopg.connect(host="db", dbname="demo", user="postgres", password=MADE["passwords"]["admin"], autocommit=True)

    def one(self, sql, *args):
        row = self.db.execute(sql, args).fetchone()
        return row and row[0]

    def change(self, serial, action, reason="a test"):
        who = self.operator if action == "hold" else self.releaser
        return who.ask("POST", f"/devices/{serial}/access", {"action": action, "reason": reason})

    def released(self, serial):
        assert self.change(serial, "release") == ("done", None)

    def configure(self, serial, content, domain="telemetry", by=None):
        return (by or self.operator).ask("PUT", f"/devices/{serial}/config/{domain}", {"schema": 1, "content": content})

    def alarms(self, serial):
        return {a["kind"]: a for a in self.operator("GET", "/alarms?limit=200")[1] if a["serial"] == serial}

    def command(self, serial, body):
        status, c = self.operator("POST", f"/devices/{serial}/commands", body)
        assert status == 202, c
        return c["id"]

    def command_state(self, serial, ident):
        return next(c for c in self.operator("GET", f"/devices/{serial}/commands?limit=200")[1] if c["id"] == ident)

    def restart(self, serial):
        status, o = self.maintainer("POST", f"/devices/{serial}/orders", {"op": "restart"})
        assert status == 202, o
        return o["id"]

    def roll_out(self, version, *devices, **more):
        """Without the wait after the first ones, unless the test asks for one."""
        status, r = self.maintainer("POST", "/rollouts", {"version": version, "devices": devices, "wait_s": 0, **more})
        assert status == 202, r
        return r["id"]

    def rollout(self, ident):
        return next(r for r in self.maintainer("GET", "/rollouts?limit=200")[1] if r["id"] == ident)

    def update(self, serial, version, **more):
        """A rollout of one device, and its order's ID."""
        ident = self.roll_out(version, serial, **more)
        return until(lambda: next((o for o in self.orders(serial) if o["rollout"] == ident), None))["id"]

    def orders(self, serial):
        return self.maintainer("GET", f"/devices/{serial}/orders")[1]

    def order_state(self, serial, ident):
        return next(o for o in self.orders(serial) if o["id"] == ident)["state"]

    def domain(self, serial, name="telemetry"):
        return next((c for c in self.operator("GET", f"/devices/{serial}/config")[1] if c["domain"] == name), None)


@pytest.fixture(scope="session")
def cloud():
    return Cloud()


@pytest.fixture
def hasty(cloud):
    """An operator of this test's own, as each has its own limits."""
    name = f"hasty-{secrets.token_hex(4)}"
    cloud.db.execute("INSERT INTO platform.operator SELECT %s, password_hash, true, false, true FROM platform.operator "
                     "WHERE name = 'operator'", (name,))
    MADE["operators"][name] = MADE["operators"]["operator"]
    api = Api(name)
    api.name = name
    return api


@pytest.fixture
def absent(cloud):
    """Devices that were never connected."""
    def make(name, n):
        cloud.db.execute("INSERT INTO platform.device (serial, expected) SELECT %s || '-' || n, true "
                         "FROM generate_series(1, %s) n", (name, n))
        return [f"{name}-{i}" for i in range(1, n + 1)]
    return make


def authority(ca, where=CA):
    return (ser.load_pem_private_key((where / f"{ca}.key").read_bytes(), None),
            x509.load_pem_x509_certificate((where / f"{ca}.pem").read_bytes()))


def signed(name, ca="manufacturer", trusts=CA / "platform.pem", where=CA):
    """A certificate for any name, as whoever has that CA's key could make."""
    issuer = authority(ca, where)
    key = ec.generate_private_key(ec.SECP256R1())
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "c").write_bytes(certificate(name, key.public_key(), issuer).public_bytes(ser.Encoding.PEM))
        (Path(d) / "k").write_bytes(key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))
        return tls_context(str(trusts), f"{d}/c", f"{d}/k")


@pytest.fixture
def device(cloud):
    """device("T-1"): a model device, connected and answered. Unless
    expected=False, the factory told of it."""
    made = []

    def make(serial, expected=True, start=True, tls=None, more=()):
        if expected:
            cloud.db.execute("INSERT INTO platform.device (serial, expected) VALUES (%s, true) ON CONFLICT DO NOTHING", (serial,))
        d = ModelDevice(serial, tls or signed(serial), more=more)
        made.append(d)
        if start:
            d.start()
            until(lambda: d.answer)
        return d
    yield make
    for d in made:
        d.stop()
