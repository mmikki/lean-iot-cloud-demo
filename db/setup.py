"""Runs once after PostgreSQL starts: the tables, the passwords, the
operators and the devices the factory made. Does nothing the second time."""

import hashlib
import json
import os
import secrets
import sys
from pathlib import Path

import psycopg
from psycopg import sql

HERE = Path(__file__).parent


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"scrypt${salt.hex()}${hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=2**26).hex()}"


DOES = {"can_operate": "commands, configuration, hold", "can_release": "release, shut out, let in again",
        "can_maintain": "software updates, restarts"}


def operators(made: dict) -> None:
    for name, o in made["operators"].items():
        does = ", ".join(what for right, what in DOES.items() if o[right])
        print(f"  {name:10} {o['password']:14} {does}")


def main() -> None:
    made = json.loads(Path(os.environ.get("SETUP_FILE", "/run/setup/setup.json")).read_text())
    if "--operators" in sys.argv:
        return operators(made)
    with psycopg.connect(host="db", dbname="demo", user="postgres", password=made["passwords"]["admin"]) as db:
        if db.execute("SELECT to_regnamespace('platform')").fetchone()[0]:
            print("setup: the database is ready already")
            return
        db.execute((HERE / "schema.sql").read_text())
        for who in ("worker", "web", "emqx", "publisher"):
            db.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                sql.Identifier(f"demo_{who}"), sql.Literal(made["passwords"][who])))
        for name, o in made["operators"].items():
            db.execute("INSERT INTO platform.operator VALUES (%s, %s, %s, %s, %s)",
                       (name, hash_password(o["password"]), *(o[right] for right in DOES)))
        for serial in made["devices"]:
            db.execute("INSERT INTO platform.device (serial, expected) VALUES (%s, true)", (serial,))
        site = made["site"]
        db.execute("INSERT INTO platform.site (name) VALUES (%s)", (site["name"],))
        db.execute("UPDATE platform.device SET site = %s, gateway = serial = %s WHERE serial = ANY(%s)",
                   (site["name"], site["gateway"], [site["gateway"], *site["devices"]]))
        db.execute("INSERT INTO platform.audit (actor, action, detail) VALUES ('setup', 'installed', '{}')")
    print(f"setup: the database is ready, with {len(made['devices'])} devices")


if __name__ == "__main__":
    main()
