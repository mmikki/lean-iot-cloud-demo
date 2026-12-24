"""What the device, the cloud and the tools share: hashes, schemas with
their conversions, and licences."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Callable

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature, encode_dss_signature
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from cryptography.exceptions import InvalidSignature

import dcbor

HASH_LEN = 16   # 128 bits; 32 for the full SHA-256 (the draft, 2.2)

V = 1   # the protocol's version, in every payload; the message type is in the topic

# A report's number is block * BLOCK + count: the block is kept in storage,
# a new one at each start and when the count runs out; the count is in RAM.
# Numbers rise across restarts, and storage is written once a start, not
# once a report (the draft, 2.3).
BLOCK = 1 << 16
FIRST_REPORT = BLOCK + 1   # a new device's first report: block 1, count 1

# The gateway's limits, the PoC's defaults (the draft, 2.2): a component
# whose configuration is larger owns several domains.
MAX_DOMAINS = 16
MAX_DOMAIN_BYTES = 1024


@dataclass(frozen=True)
class Limits:
    """What the integrator chooses at build time (the draft, 2.11). The
    device announces what the cloud needs in its registration, at each
    connection."""
    domains: int = MAX_DOMAINS            # the most a device has
    domain_bytes: int = MAX_DOMAIN_BYTES  # the largest content of one domain
    local_edits: bool = True              # False: no licences, no audit queue, never drifts
    audit_events: int = 32                # the audit queue's length; 0 for none
    licence_id_bytes: int = 32            # the largest licence ID the audit keeps
    reasons: bool = True                  # the tool's reason code passed through
    max_packet: int = 4096                # the client's largest packet (the simple model's registration)

    def __post_init__(self):
        if not self.local_edits and self.audit_events:
            raise ValueError("a device without local edits has no audit queue")
        if self.domain_bytes > self.max_packet - 128:
            raise ValueError("a domain must fit one message")

    def announce(self) -> dict:
        """The registration's config section: what the cloud checks."""
        return {"domains": self.domains, "domain_bytes": self.domain_bytes,
                "local_edits": self.local_edits, "audit_events": self.audit_events,
                "max_packet": self.max_packet}


NO_EDITS = Limits(local_edits=False, audit_events=0)


def h(content: bytes) -> bytes:
    return hashlib.sha256(content).digest()[:HASH_LEN]


EMPTY = dcbor.encode({})          # the empty domain (the draft, 2.4)
EMPTY_HASH = h(EMPTY)


# --- Schemas ----------------------------------------------------------------

# A field: (type, required). Types: int, bool, str, a list of a schema (a
# dict of fields) for a list of maps, or Rows(n): a positional table, rows
# of n integers, for a large domain (the draft, 2.2).
Fields = dict[str, tuple[object, bool]]


@dataclass(frozen=True)
class Rows:
    columns: int


@dataclass(frozen=True)
class Schema:
    domain: str
    version: int
    fields: Fields
    # From the previous version: None if compatible (the content stays as
    # it is), else a function of the decoded content.
    convert: Callable[[dict], dict] | None = None

    def valid(self, value) -> bool:
        """The empty domain is valid in every schema: no configuration."""
        return value == {} or _valid(self.fields, value)


def _valid(fields: Fields, value) -> bool:
    if not isinstance(value, dict) or not set(value) <= set(fields):
        return False
    for name, (kind, required) in fields.items():
        if name not in value:
            if required:
                return False
            continue
        v = value[name]
        if isinstance(kind, Rows):
            if not isinstance(v, list) or not all(
                    isinstance(r, list) and len(r) == kind.columns
                    and all(isinstance(x, int) and not isinstance(x, bool) for x in r) for r in v):
                return False
        elif isinstance(kind, dict):
            if not isinstance(v, list) or not all(_valid(kind, x) for x in v):
                return False
        elif kind is int:
            if not isinstance(v, int) or isinstance(v, bool):
                return False
        elif not isinstance(v, kind):
            return False
    return True


RULE = {"name": (str, True), "dir": (str, True), "from": (str, True), "to": (str, True), "qos": (int, True)}

SCHEMAS: dict[tuple[str, int], Schema] = {}


def schema(domain: str, version: int, fields: Fields, convert=None) -> Schema:
    s = Schema(domain, version, fields, convert)
    SCHEMAS[(domain, version)] = s
    return s


schema("telemetry", 1, {"enabled": (bool, True), "interval_s": (int, False)})
schema("telemetry", 2, {"enabled": (bool, True), "interval_s": (int, False), "batch": (int, False)})  # compatible
def _seconds_to_ms(c: dict) -> dict:
    c = dict(c)
    if "interval_s" in c:
        c["interval_ms"] = c.pop("interval_s") * 1000
    return c


schema("telemetry", 3, {"enabled": (bool, True), "interval_ms": (int, False), "batch": (int, False)},
       convert=_seconds_to_ms)   # incompatible
schema("fwd", 1, {"rules": (RULE, True)})
schema("mqtt", 1, {"keep_alive_s": (int, True), "backoff_min_ms": (int, True), "backoff_max_ms": (int, True),
                   "refused_delay_s": (int, True)})
schema("debug", 1, {"level": (int, True)})

# Phase 3's complex domain: a multichannel sensor's calibration, unique to
# each device, in fixed point, split over as many domains as the limit asks.
CHANNEL = {"ch": (int, True), "offset": (int, True), "gain": (int, True), "tc": (int, True)}
CAL_DOMAINS = [f"cal{i}" for i in range(8)]
for _d in CAL_DOMAINS:
    schema(_d, 1, {"channels": (CHANNEL, True)})


def convert(domain: str, content: bytes, old: int, new: int) -> bytes:
    """The conversion the firmware and the cloud both run: content in
    schema `old` to `new`, through every version between."""
    value = dcbor.decode(content)
    for v in range(old + 1, new + 1):
        s = SCHEMAS[(domain, v)]
        if s.convert is not None and value != {}:
            value = s.convert(value)
    return dcbor.encode(value)


# --- Licences (the draft, 2.8) ---------------------------------------------------
#
# The client's example, on ECDSA P-256 with SHA-256, which a device that
# speaks TLS links already: the signature as r || s, 64 bytes, as PSA
# Crypto verifies it (the C spike's recon_psa.c).

@dataclass
class LicensingServer:
    key: ec.EllipticCurvePrivateKey = field(default_factory=lambda: ec.generate_private_key(ec.SECP256R1()))

    @property
    def public(self) -> ec.EllipticCurvePublicKey:
        return self.key.public_key()

    def point(self) -> bytes:
        """The public key as an uncompressed point, 65 bytes, for PSA."""
        return self.public.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)

    def issue(self, licence_id: str, device: str, domains: list[str], not_after: int) -> bytes:
        body = dcbor.encode({"id": licence_id, "device": device, "domains": sorted(domains),
                             "not_after": not_after})
        r, s = decode_dss_signature(self.key.sign(body, ec.ECDSA(hashes.SHA256())))
        return dcbor.encode({"body": body, "sig": r.to_bytes(32, "big") + s.to_bytes(32, "big")})


def licence_verifier(public: ec.EllipticCurvePublicKey):
    """The client's example of the integrator's licence verifier: given
    the licence, the device's serial number, the domain and the time, the
    licence ID, or None and why not. The protocol never reads a licence."""
    def verify(licence: bytes, device: str, domain: str, now: int) -> tuple[str | None, str]:
        body, why = verify_licence(public, licence, device, domain, now)
        return (body["id"] if body else None), why
    # The key as an uncompressed point, for the replay on a target (fw/).
    verify.point = public.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    return verify


def verify_licence(public: ec.EllipticCurvePublicKey, licence: bytes, device: str, domain: str,
                   now: int) -> tuple[dict | None, str]:
    """The licence's body, or None and why not."""
    try:
        outer = dcbor.decode(licence)
        sig = outer["sig"]
        if len(sig) != 64:
            raise InvalidSignature
        der = encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big"))
        public.verify(der, outer["body"], ec.ECDSA(hashes.SHA256()))
        body = dcbor.decode(outer["body"])
    except (dcbor.NotDeterministic, InvalidSignature, KeyError, TypeError):
        return None, "signature"
    if body["device"] != device:
        return None, "device"
    if domain not in body["domains"]:
        return None, "domain"
    if now > body["not_after"]:
        return None, "expired"
    return body, "ok"
