"""Takes one release that the maker has signed into the database. Runs once
for each, from ./demo.sh release. It has only the maker's public keys, and a
database user that can add a release and nothing else.

It also tells the cloud whom each version trusts, as it finds the CAs in the
signed files, and which of the platform's CAs was stolen.

    python -m demo.publish 1.1.0
    python -m demo.publish --cas    no release: the CAs, and the version that the boards leave the factory with
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import uuid
from pathlib import Path

import psycopg
from cryptography.hazmat.primitives import serialization as ser

from .image import Invalid, certificates, read

RELEASES = Path(os.environ.get("RELEASES_DIR", "/releases"))
CAS_FILE = Path(os.environ.get("CAS_FILE", "/cas/cas.json"))     # from the factory (device/factory.py, cas_in_use)
VERSION = re.compile(r"(0|[1-9]\d{0,2})\.(0|[1-9]\d{0,2})\.(0|[1-9]\d{0,4})", re.ASCII)


def number(version: str) -> tuple[int, ...]:
    return tuple(map(int, version.split(".")))


def checked(version: str, files: dict[str, bytes], keys: list, model: uuid.UUID) -> int:
    """The release's security counter, if its files are what they should be."""
    counters = set()
    for place, data in files.items():
        try:
            image = read(data, keys, model)
        except Invalid as e:
            raise Invalid(f"the file for place {place}: {e}") from None
        if (image.version, image.place) != (version, place):
            raise Invalid(f"the file for {version}, place {place}, says {image.version}, place {image.place}")
        counters.add(image.counter)
    if len(counters) != 1:
        raise Invalid("its two files have different security counters")
    return counters.pop()


def trusted(files: list[bytes], cas: list[dict], serves: str, new: bool = True) -> set[bytes]:
    """The fingerprints of the CAs in one kind's files, if they are the ones to trust. A wrong one would reach a device only to
    come back, or let a thief in."""
    known = {c["sha256"]: c for c in cas}
    found = [{hashlib.sha256(der).hexdigest() for der in certificates(data)} for data in files]
    if any(f != found[0] for f in found):
        raise Invalid("its files differ in whom they trust")
    if found[0] - known.keys():
        raise Invalid("it trusts a CA that nobody knows here")
    brings = [known[f] for f in found[0]]
    if any(c["serves"] != serves for c in brings):
        raise Invalid("it trusts the CA of another kind of device's server")
    if not any(c["state"] == "in use" for c in brings):
        raise Invalid("it doesn't trust the CA that is in use: a device with it couldn't connect")
    if new and any(c["state"] == "stolen" for c in brings):
        raise Invalid("it trusts a CA whose key was stolen")
    return {bytes.fromhex(f) for f in found[0]}


def tell_of(db: psycopg.Connection, cas: list[dict]) -> None:
    """The CAs themselves. That one was stolen is never taken back."""
    for c in cas:
        db.execute("INSERT INTO platform.ca (sha256, name, serves) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                   (bytes.fromhex(c["sha256"]), c["name"], c["serves"]))
        if c["state"] == "stolen":
            db.execute("UPDATE platform.ca SET stolen_at = now() WHERE sha256 = %s AND stolen_at IS NULL",
                       (bytes.fromhex(c["sha256"]),))


def trusts(db: psycopg.Connection, model: str, version: str, cas: set[bytes]) -> None:
    for ca in cas:
        db.execute("INSERT INTO platform.firmware_ca (model, version, ca) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                   (model, version, ca))


def publish(db: psycopg.Connection, version: str, files: dict[tuple[str, str], bytes], counter: int) -> bool:
    """False if it is there already, the very same. A file is for a model and a place in its flash."""
    digests = {key: hashlib.sha256(data).digest() for key, data in files.items()}
    db.execute("SELECT pg_advisory_xact_lock(1)")       # one at a time: each is compared with those before
    there = {(model, place): digest for model, place, digest in db.execute(
        "SELECT model, place, sha256 FROM platform.release_file WHERE version = %s", (version,)).fetchall()}
    if there:
        if there != digests:
            raise Invalid(f"{version} is there already with another content. A release is never changed: "
                          "take a new version")
        return False
    for other, its in db.execute("SELECT version, counter FROM platform.release").fetchall():
        if number(other) > number(version):
            raise Invalid(f"{other} is there already, and a release must be newer than those before it")
        if its > counter:
            raise Invalid(f"its security counter is {counter}, and {other} has {its}: devices would refuse it")
    db.execute("INSERT INTO platform.release (version, counter) VALUES (%s, %s)", (version, counter))
    for (model, place), data in files.items():
        db.execute("INSERT INTO platform.release_file (version, model, place, content, sha256) VALUES (%s, %s, %s, %s, %s)",
                   (version, model, place, data, digests[model, place]))
    return True


def take(db: psycopg.Connection, version: str | None) -> bool:
    """A release, or without one the factory's version: every kind's files, or none."""
    accept, cas = json.loads((RELEASES / "accept.json").read_text()), json.loads(CAS_FILE.read_text())
    keys = [ser.load_pem_public_key(k.encode()) for k in accept["keys"]]
    says, folder, places = (version, version, "AB") if version else (accept["factory_version"], "factory", "A")
    kinds = {k["model"]: (k, {p: (RELEASES / folder / k["folder"] / f"{p}.bin").read_bytes() for p in places})
             for k in accept["kinds"]}
    counters = {checked(says, files, keys, uuid.UUID(k["model_id"])) for k, files in kinds.values()}
    if len(counters) != 1:
        raise Invalid("its kinds have different security counters")
    with db.transaction():
        tell_of(db, cas)
        all_files = {(model, place): data for model, (_, files) in kinds.items() for place, data in files.items()}
        new = bool(version) and publish(db, version, all_files, counters.pop())
        for model, (k, files) in kinds.items():
            trusts(db, model, says, trusted(list(files.values()), cas, k["serves"], new))
    return new


def main() -> None:
    version = sys.argv[1] if len(sys.argv) == 2 else ""
    if version != "--cas" and not VERSION.fullmatch(version):
        raise SystemExit("publish: a version of three numbers, such as 1.1.0")
    password = Path(os.environ.get("SECRETS_DIR", "/run/secrets")) / "db-password"
    try:
        with psycopg.connect(host="db", dbname="demo", user="demo_publisher", password=password.read_text(),
                             connect_timeout=5) as db:
            new = take(db, None if version == "--cas" else version)
    except FileNotFoundError as e:
        raise SystemExit(f"publish: {e.filename} is missing. Was ./demo.sh up done?") from None
    except Invalid as e:
        raise SystemExit(f"publish: refused: {e}") from None
    except psycopg.OperationalError as e:
        raise SystemExit(f"publish: no database ({e}). Is the demo running? ./demo.sh up") from None
    if version == "--cas":
        print("publish: the cloud knows whom the boards trust")
    else:
        print(f"publish: {version} is checked and " + ("in the cloud" if new else "was in the cloud already"))


if __name__ == "__main__":
    main()
