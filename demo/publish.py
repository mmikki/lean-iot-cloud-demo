"""Takes one release that the maker has signed into the database. Runs once
for each, from ./demo.sh release. It has only the maker's public keys, and a
database user that can add a release and nothing else.

    python -m demo.publish 1.1.0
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

from .image import Invalid, read

RELEASES = Path(os.environ.get("RELEASES_DIR", "/releases"))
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


def publish(db: psycopg.Connection, version: str, files: dict[str, bytes], counter: int, model: str) -> bool:
    """False if it is there already, the very same."""
    digests = {place: hashlib.sha256(data).digest() for place, data in files.items()}
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(1)")       # one at a time: each is compared with those before
        there = dict(db.execute("SELECT place, sha256 FROM platform.release_file WHERE version = %s", (version,)).fetchall())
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
        db.execute("INSERT INTO platform.release (version, model, counter) VALUES (%s, %s, %s)", (version, model, counter))
        for place, data in files.items():
            db.execute("INSERT INTO platform.release_file (version, place, content, sha256) VALUES (%s, %s, %s, %s)",
                       (version, place, data, digests[place]))
    return True


def main() -> None:
    version = sys.argv[1] if len(sys.argv) == 2 else ""
    if not VERSION.fullmatch(version):
        raise SystemExit("publish: a version of three numbers, such as 1.1.0")
    try:
        accept = json.loads((RELEASES / "accept.json").read_text())
        files = {place: (RELEASES / version / f"{place}.bin").read_bytes() for place in ("A", "B")}
    except FileNotFoundError as e:
        raise SystemExit(f"publish: the maker hasn't made {e.filename}") from None
    keys = [ser.load_pem_public_key(k.encode()) for k in accept["keys"]]
    password = Path(os.environ.get("SECRETS_DIR", "/run/secrets")) / "db-password"
    try:
        counter = checked(version, files, keys, uuid.UUID(accept["model_id"]))
        with psycopg.connect(host="db", dbname="demo", user="demo_publisher", password=password.read_text(),
                             connect_timeout=5) as db:
            new = publish(db, version, files, counter, accept["model"])
    except Invalid as e:
        raise SystemExit(f"publish: refused: {e}") from None
    except psycopg.OperationalError as e:
        raise SystemExit(f"publish: no database ({e}). Is the demo running? ./demo.sh up") from None
    print(f"publish: {version} is checked and " + ("in the cloud" if new else "was in the cloud already"))


if __name__ == "__main__":
    main()
