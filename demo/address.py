"""The addresses of the database and the broker, found without waiting for a
name server that doesn't answer: that takes 20 seconds, which neither httpx's
timeout nor PostgreSQL's connect_timeout covers. Podman 4.9 on Ubuntu 24.04
leaves lookups unanswered for a while after any container starts or stops."""

from __future__ import annotations

import os
import socket
import threading
import time

import psycopg

LOOKUP_S = 1.0      # how long anyone waits for one lookup


class Unknown(Exception):
    pass


class Address:
    """The last known address counts when a lookup fails, or isn't answered,
    until a connection to it fails too: tell forget() of that."""

    def __init__(self, host: str):
        self.host = host
        self.known: str | None = None
        self.asking: threading.Thread | None = None
        self.since = 0.0
        self.lock = threading.Lock()

    def _ask(self) -> None:
        try:
            self.known = socket.getaddrinfo(self.host, None, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
        except OSError:
            pass

    def forget(self, address: str) -> None:
        if self.known == address:
            self.known = None

    def now(self) -> str:
        with self.lock:             # one lookup at a time, however many wait for it
            if self.asking is None or not self.asking.is_alive():
                self.asking = threading.Thread(target=self._ask, name="lookup", daemon=True)
                self.since = time.monotonic()
                self.asking.start()
            asking, left = self.asking, self.since + LOOKUP_S - time.monotonic()
        asking.join(max(0.0, left))
        known = self.known
        if known is None:
            raise Unknown(f"no address is known for {self.host}")
        return known


DATABASE = Address(os.environ.get("DB_HOST", "db"))


def connect_to_database(user: str, password: str, **kw) -> psycopg.Connection:
    try:
        address = DATABASE.now()
    except Unknown as e:
        raise psycopg.OperationalError(str(e)) from None
    try:
        return psycopg.connect(host=DATABASE.host, hostaddr=address, dbname="demo", user=user, password=password,
                               connect_timeout=3, **kw)
    except psycopg.OperationalError:
        DATABASE.forget(address)
        raise
