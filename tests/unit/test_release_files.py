"""The cloud's check of a signed file (demo/image.py), with files made here:
the format is MCUboot's, and test.sh has real ones."""

import hashlib
import struct
import uuid

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec, utils
from demo.image import MOST, Image, Invalid, certificates, read
from demo.publish import checked, trusted
from factory import new_ca

RELEASE, SPARE, OTHER = (ec.generate_private_key(ec.SECP256R1()) for _ in range(3))
KEYS = [RELEASE.public_key(), SPARE.public_key()]
MODEL = uuid.UUID("2f0c9a4e-6d1b-4c55-9a37-5e1f0b7c8d21")


def item(tag, value):
    return struct.pack("<HH", tag, len(value)) + value


def area(magic, items):
    return struct.pack("<HH", magic, len(items) + 4) + items


def signed(version=(1, 1, 0), address=0x10000, key=RELEASE, model=MODEL, counter=0, flags=0x100, build=0, body=b"x" * 100,
           protected=None, claim=None, more=b""):
    if protected is None:
        protected = area(0x6908, item(0x50, struct.pack("<I", counter)) + item(0x75, model.bytes))
    head = struct.pack("<IIHHIIBBHI4x", 0x96F3B83D, address, 32, len(protected), len(body), flags, *version, build)
    data = head + body + protected
    digest = hashlib.sha256(data).digest()
    public = (claim or key).public_key().public_bytes(ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo)
    return data + area(0x6907, item(0x10, digest) + item(0x01, hashlib.sha256(public).digest())
                       + item(0x22, key.sign(digest, ec.ECDSA(utils.Prehashed(hashes.SHA256())))) + more)


def test_a_right_one():
    assert read(signed(), KEYS, MODEL) == Image("1.1.0", "A", 0)
    assert read(signed((1, 20, 300), 0xA0000, SPARE, counter=7), KEYS, MODEL) == Image("1.20.300", "B", 7)


@pytest.mark.parametrize("why, data", [
    ("isn't this maker's", signed(key=OTHER)),
    ("signature is wrong", signed(key=OTHER, claim=RELEASE)),       # it says that it is ours
    ("another model", signed(model=uuid.UUID(int=1))),
    ("no place", signed(address=0x20000)),
    ("no place", signed(build=5)),
    ("of the kind", signed(flags=0x120)),
    ("something after", signed() + b"x"),
    ("room for", signed(body=b"x" * MOST)),
    ("another model", signed(protected=area(0x6908, item(0x50, bytes(4))))),
    ("no security counter", signed(protected=area(0x6908, item(0x75, MODEL.bytes)))),
    ("there twice", signed(more=item(0x10, bytes(32)))),
    ("cut short", b""),
])
def test_a_wrong_one(why, data):
    with pytest.raises(Invalid, match=why):
        read(data, KEYS, MODEL)


def test_no_byte_can_be_changed_or_left_out():
    good = signed()
    for n in range(len(good)):
        with pytest.raises(Invalid):
            read(good[:n], KEYS, MODEL)
        with pytest.raises(Invalid):
            read(good[:n] + bytes([good[n] ^ 1]) + good[n + 1:], KEYS, MODEL)


def test_the_two_files_of_a_release_belong_together():
    a, b = signed(), signed(address=0xA0000)
    assert checked("1.1.0", {"A": a, "B": b}, KEYS, MODEL) == 0
    for version, files in (("1.1.0", {"A": b, "B": a}), ("1.2.0", {"A": a, "B": b}),
                           ("1.1.0", {"A": a, "B": signed(address=0xA0000, counter=1)})):
        with pytest.raises(Invalid):
            checked(version, files, KEYS, MODEL)


# --- The CAs in a release ---------------------------------------------------------

def authority(serves, state):
    cert = new_ca(f"{serves}, {state}")[1]
    return {"name": f"{serves}, {state}", "serves": serves, "state": state, "pem": cert.public_bytes(ser.Encoding.PEM).decode(),
            "sha256": cert.fingerprint(hashes.SHA256()).hex()}, cert.public_bytes(ser.Encoding.DER)


(STOLEN, D_STOLEN), (IN_USE, D_IN_USE), (NEXT, D_NEXT), (GATEWAYS, D_GATEWAYS) = (authority(*a) for a in (
    ("platform", "stolen"), ("platform", "in use"), ("platform", "spare"), ("gateways", "in use")))
CAS = [STOLEN, IN_USE, NEXT, GATEWAYS]
STRANGE = authority("platform", "spare")[1]


def with_cas(*ders, more=b"\x30\x82\x01\x00 0\x82 no certificate"):
    return b"code" + b"between".join(ders) + more


def test_the_cas_are_read_from_the_signed_file_itself():
    assert certificates(with_cas()) == set()
    assert certificates(with_cas(D_IN_USE, D_NEXT)) == {D_IN_USE, D_NEXT}
    assert certificates(D_IN_USE[:-1]) == set()


def test_what_a_release_trusts():
    both = {bytes.fromhex(c["sha256"]) for c in (IN_USE, NEXT)}
    a, b = with_cas(D_IN_USE, D_NEXT), b"place B" + with_cas(D_IN_USE, D_NEXT)
    assert trusted([a, b], CAS, "platform") == both
    assert trusted([with_cas(D_GATEWAYS)], CAS, "gateways") == {bytes.fromhex(GATEWAYS["sha256"])}
    # One from before the theft is there already, and must still be known for what it is.
    assert trusted([with_cas(D_STOLEN, D_IN_USE)], CAS, "platform", new=False) == {
        bytes.fromhex(c["sha256"]) for c in (STOLEN, IN_USE)}


@pytest.mark.parametrize("why, files, serves", [
    ("stolen", [with_cas(D_STOLEN, D_IN_USE)], "platform"),
    ("nobody knows", [with_cas(D_IN_USE, STRANGE)], "platform"),
    ("another", [with_cas(D_IN_USE, D_GATEWAYS)], "platform"),
    ("another", [with_cas(D_IN_USE)], "gateways"),
    ("couldn't connect", [with_cas(D_NEXT)], "platform"),
    ("couldn't connect", [with_cas()], "platform"),
    ("differ", [with_cas(D_IN_USE), with_cas(D_IN_USE, D_NEXT)], "platform"),
])
def test_a_release_with_the_wrong_cas_is_refused(why, files, serves):
    with pytest.raises(Invalid, match=why):
        trusted(files, CAS, serves)
