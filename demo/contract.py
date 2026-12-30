"""The device's contract: the client's JSON Schemas, copied unchanged from its
pinned release into contract/schemas. What doesn't fit them is dropped, in
both directions."""

from __future__ import annotations

import functools
import json
import math
import re
from pathlib import Path

import dcbor
from jsonschema import Draft7Validator, FormatChecker
from referencing import Registry, Resource

SCHEMAS = Path(__file__).resolve().parents[1] / "contract/schemas"
SERIAL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}", re.ASCII)
NAME = re.compile(r"[a-z][a-z0-9_]{0,31}", re.ASCII)

NEW_NAME = re.compile(r"[a-z0-9_]{1,32}", re.ASCII)


class Invalid(ValueError):
    """A message that isn't as the contract says."""


@functools.cache
def _schemas() -> tuple[dict[str, dict], Registry]:
    schemas = {str(p.relative_to(SCHEMAS)): json.loads(p.read_text()) for p in SCHEMAS.rglob("*.schema.json")}
    return schemas, Registry().with_resources((s["$id"], Resource.from_contents(s)) for s in schemas.values())


@functools.cache
def _validator(name: str) -> Draft7Validator:
    schemas, registry = _schemas()
    return Draft7Validator(schemas[f"{name}.schema.json"], registry=registry, format_checker=FormatChecker())


def cbor_as_json(v):
    """Decoded CBOR as the recon schemas describe it: bytes in hex."""
    if isinstance(v, bytes):
        return v.hex()
    if isinstance(v, dict):
        return {k: cbor_as_json(x) for k, x in v.items()}
    if isinstance(v, list):
        return [cbor_as_json(x) for x in v]
    return v


def check(name: str, message) -> None:
    error = next(_validator(name).iter_errors(message), None)
    if error is not None:
        raise Invalid(f"{name}: {error.message[:200]}")


def check_known(name: str, message) -> None:
    """As check(), but a newer device may send names that we don't know
    (docs/health.md, section 3): they pass, if they look like names. What we
    know must be right."""
    for error in _validator(name).iter_errors(message):
        if error.validator == "additionalProperties" and error.validator_value is False:
            new = error.instance.keys() - error.schema["properties"].keys()
        elif "propertyNames" in error.absolute_schema_path and error.absolute_path:
            new = {error.instance}
        else:
            raise Invalid(f"{name}: {error.message[:200]}")
        if not all(NEW_NAME.fullmatch(n) for n in new):
            raise Invalid(f"{name}: {error.message[:200]}")


def read_cbor(payload: bytes, limit: int = 65536) -> dict:
    """A message of the configuration's CBOR."""
    if len(payload) > limit:
        raise Invalid("too large")
    try:
        message = dcbor.decode(payload)
        if dcbor.encode(message) != payload:
            raise Invalid("not deterministic CBOR")
    except Invalid:
        raise
    except Exception as e:      # the decoder is the proof of concept's: it raises what it meets
        raise Invalid(f"not CBOR: {type(e).__name__}") from None
    return message


def read_json(payload: bytes, limit: int = 8192) -> dict:
    """A JSON object from a device: small, and with no numbers that JSON
    doesn't have or text that PostgreSQL can't keep."""
    if len(payload) > limit:
        raise Invalid(f"{len(payload)} bytes, more than {limit}")

    def no(constant):
        raise Invalid(f"{constant} is no JSON number")

    def number(text):
        return value if math.isfinite(value := float(text)) else no("a number past all")
    try:
        message = json.loads(payload.decode("utf-8"), parse_constant=no, parse_float=number)
        json.dumps(message, ensure_ascii=False).encode()        # half a character, as "\\ud800", has no bytes
    except Invalid:
        raise
    except (ValueError, RecursionError) as e:
        raise Invalid(f"not JSON: {type(e).__name__}") from None
    if not isinstance(message, dict):
        raise Invalid("not a JSON object")
    if b"\\u0000" in payload or b"\x00" in payload:
        raise Invalid("a NUL in the text")
    return message
