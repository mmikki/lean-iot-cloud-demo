"""What a signed firmware file says of itself, once its signature is found
right: the format of MCUboot's images, as the client's boot loader takes
them. The device makes its own check, and that one decides. This one finds a
mistake before any device is asked (docs/software-updates.md, section 5)."""

from __future__ import annotations

import hashlib
import struct
import uuid
from dataclasses import dataclass

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec, utils

MAGIC, PROTECTED, UNPROTECTED = 0x96F3B83D, 0x6908, 0x6907
ROM_FIXED = 0x100                                   # built for the address in the header
KEY_HASH, SHA256, ECDSA, COUNTER, MODEL = 0x01, 0x10, 0x22, 0x50, 0x75
PLACES = {0x10000: "A", 0xA0000: "B"}               # the client's boards/mps2-an386/chip_flash.h
MOST = 0x50000 - 0x2000                             # a place, without the boot loader's own page


class Invalid(ValueError):
    """Why the file isn't one of ours."""


@dataclass(frozen=True)
class Image:
    version: str
    place: str
    counter: int


def _items(data: bytes, at: int, magic: int) -> tuple[dict[int, bytes], int]:
    """An area of tagged items, each at most once, and where it ends."""
    if at + 4 > len(data):
        raise Invalid("it is cut short")
    found, size = struct.unpack_from("<HH", data, at)
    end, at = at + size, at + 4
    if found != magic or size < 4 or end > len(data):
        raise Invalid("its items aren't where they should be")
    items: dict[int, bytes] = {}
    while at < end:
        if at + 4 > end:
            raise Invalid("an item is cut short")
        tag, n = struct.unpack_from("<HH", data, at)
        at += 4
        if at + n > end or tag in items:
            raise Invalid("an item is cut short, or there twice")
        items[tag] = data[at:at + n]
        at += n
    return items, end


def certificates(data: bytes) -> set[bytes]:
    """Every certificate in the firmware, as DER: whom it trusts, by what was signed and not by what anybody says of it."""
    found, at = set(), -1
    while (at := data.find(b"\x30\x82", at + 1)) >= 0:
        der = data[at:at + 4 + int.from_bytes(data[at + 2:at + 4], "big")]
        try:
            x509.load_der_x509_certificate(der)
        except ValueError:
            continue
        found.add(der)
    return found


def read(data: bytes, keys: list[ec.EllipticCurvePublicKey], model: uuid.UUID) -> Image:
    if len(data) > MOST:
        raise Invalid(f"{len(data)} bytes, and there is room for {MOST}")
    if len(data) < 32:
        raise Invalid("it is cut short")
    magic, address, header, protected, size, flags, major, minor, patch, build = struct.unpack_from("<IIHHIIBBHI", data)
    if magic != MAGIC or flags != ROM_FIXED or header < 32:
        raise Invalid("it isn't a firmware image of the kind the devices take")
    # What the signature covers: the header, the firmware and the protected items.
    kept, end = _items(data, header + size, PROTECTED)
    if end != header + size + protected:
        raise Invalid("its items aren't where they should be")
    items, last = _items(data, end, UNPROTECTED)
    if last != len(data):
        raise Invalid("there is something after its end")
    digest = hashlib.sha256(data[:end]).digest()
    if items.get(SHA256) != digest:
        raise Invalid("it has been damaged, or changed")
    key = next((k for k in keys if hashlib.sha256(k.public_bytes(
        ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo)).digest() == items.get(KEY_HASH)), None)
    if key is None:
        raise Invalid("it is signed with a key that isn't this maker's")
    try:
        key.verify(items.get(ECDSA, b""), digest, ec.ECDSA(utils.Prehashed(hashes.SHA256())))
    except InvalidSignature:
        raise Invalid("its signature is wrong") from None
    if kept.get(MODEL) != model.bytes:
        raise Invalid("it is for another model")
    if address not in PLACES or build:
        raise Invalid("it is for no place that the devices have, or has a build number")
    if len(kept.get(COUNTER, b"")) != 4:
        raise Invalid("it has no security counter")
    return Image(f"{major}.{minor}.{patch}", PLACES[address], struct.unpack("<I", kept[COUNTER])[0])
