"""Experiment 4: the client's proof of concept's own tests, with each device's
state saved to PostgreSQL and loaded back after every operation. What is
loaded must equal what was saved, and is what the next operation works on."""
import os
import sys
import weakref

import psycopg
import pytest

sys.path.insert(0, "/work")
import cloud  # noqa: E402  the proof of concept's
from demo import config_store  # noqa: E402

DSN = os.environ["ADMIN_DSN"]          # an empty database with the schema: each cloud's is copied from it
admin = psycopg.connect(DSN, dbname="postgres", autocommit=True)
template = psycopg.conninfo.conninfo_to_dict(DSN)["dbname"]
trips = clouds = 0


def drop(conn, name):
    conn.close()
    admin.execute(f"DROP DATABASE {name} WITH (FORCE)")


class StoredCloud(cloud.Cloud):
    """Each has a database of its own: some scenarios have two clouds."""

    def __init__(self):
        global clouds
        super().__init__()
        clouds += 1
        name = f"{template}_{clouds}"
        admin.execute(f"CREATE DATABASE {name} TEMPLATE {template} STRATEGY file_copy")
        self.conn = psycopg.connect(DSN, dbname=name, autocommit=True)
        weakref.finalize(self, drop, self.conn, name)
        self.contents = config_store.Contents(self.conn)

    def _around(self, name, serial, *a, **kw):
        global trips
        with self.conn.transaction():
            if serial in self.devices:
                self._trip(serial)      # a test may have changed the record by hand
            try:
                return getattr(super(), name)(serial, *a, **kw)
            finally:
                self._trip(serial)
                trips += 1

    def _trip(self, serial):
        rec = self.devices[serial]
        conn = self.conn
        conn.execute("INSERT INTO platform.device (serial, expected) VALUES (%s, true) ON CONFLICT DO NOTHING", (serial,))
        config_store.save(conn, rec, self.contents)
        back = config_store.load(conn, serial, self.contents, rec.product)
        for field in rec.__dataclass_fields__:
            was, now = getattr(rec, field), getattr(back, field)
            if field == "n":
                was = {k: v for k, v in was.items() if v}
            assert now == was, (serial, field, was, now)
        rec.__dict__.update(back.__dict__)      # the tests hold on to the object


for _name in ("manufactured", "registered", "desire", "receive", "resend", "resolve"):
    setattr(StoredCloud, _name, (lambda n: lambda self, serial, *a, **kw: self._around(n, serial, *a, **kw))(_name))
cloud.Cloud = StoredCloud


def pytest_terminal_summary(terminalreporter):
    terminalreporter.write_line(f"{trips} operations, each saved and loaded back; {clouds} clouds, each with its own database")


def pytest_collection_modifyitems(items):
    """The two files with many small tests, dealt out over three databases."""
    if os.environ.get("SHARD"):
        items[:] = items[int(os.environ["SHARD"])::3]
