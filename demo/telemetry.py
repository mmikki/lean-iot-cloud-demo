"""Where readings go (docs/architecture.md, section 6). This is the part to
replace in production: docs/production.md, section 4."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Protocol

from psycopg import Connection

from .contract import NAME, Invalid

MOST_VALUES = 16


@dataclass(frozen=True)
class Reading:
    serial: str
    received_at: dt.datetime
    at: dt.datetime         # the same, or when its site's gateway got it
    name: str
    value: float | None     # None: the device tried, and the reading failed


class TelemetrySink(Protocol):
    def store(self, readings: list[Reading]) -> None: ...


class PostgresSink:
    def __init__(self, db: Connection):
        self.db = db

    def store(self, readings: list[Reading]) -> None:
        with self.db.cursor() as c:
            c.executemany("INSERT INTO telemetry.reading (serial, received_at, at, name, value) VALUES (%s, %s, %s, %s, %s)",
                          [(r.serial, r.received_at, r.at, r.name, r.value) for r in readings])


def readings(serial: str, message: dict, received_at: dt.datetime, at: dt.datetime | None = None) -> list[Reading]:
    """The reference application's telemetry: numbers by name, one level."""
    if len(message) > MOST_VALUES:
        raise Invalid(f"more than {MOST_VALUES} values")
    out = []
    for name, value in message.items():
        if not NAME.fullmatch(name):
            raise Invalid("a reading's name")
        if isinstance(value, bool) or not isinstance(value, (int, float, type(None))) or abs(value or 0) > 1e300:
            raise Invalid(f"{name} is no number")
        out.append(Reading(serial, received_at, at or received_at, name, value))
    return out
