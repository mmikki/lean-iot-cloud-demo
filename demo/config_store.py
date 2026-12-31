"""The reconciliation's state in PostgreSQL (docs/data-model.md, section 4).

The logic is the client's proof of concept, recon/cloud.py, unchanged: it
works on one device's Record in memory. This loads that Record, and saves it
in the same transaction as whatever led to the change. The caller locks the
device's row first, so that one device has one writer."""

from __future__ import annotations

from collections.abc import Iterator, MutableMapping

import dcbor
from cloud import Record
from psycopg import Connection
from psycopg.types.json import Jsonb

NO_LIFE = 0     # the contract's lives are never 0


def to_json(v):
    """A CBOR value as JSON a person can read in SQL: bytes as {"$hex": ...}."""
    if isinstance(v, bytes):
        return {"$hex": v.hex()}
    if isinstance(v, dict):
        return {k: to_json(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [to_json(x) for x in v]
    return v


def from_json(v):
    if isinstance(v, dict):
        return bytes.fromhex(v["$hex"]) if v.keys() == {"$hex"} else {k: from_json(x) for k, x in v.items()}
    if isinstance(v, list):
        return [from_json(x) for x in v]
    return v


class Contents(MutableMapping):
    """Cloud.contents, in the table: (domain, schema, hash) to its bytes."""

    def __init__(self, db: Connection):
        self.db = db

    def __getitem__(self, key: tuple[str, int, bytes]) -> bytes:
        row = self.db.execute("SELECT bytes FROM platform.config_content WHERE (domain, schema, hash) = (%s, %s, %s)",
                              key).fetchone()
        if row is None:
            raise KeyError(key)
        return row[0]

    def __setitem__(self, key: tuple[str, int, bytes], content: bytes) -> None:
        # A hash names one content, so there is never anything to update.
        self.db.execute("INSERT INTO platform.config_content VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                        (*key, content))

    def __delitem__(self, key) -> None:
        raise TypeError("contents are kept")

    def __iter__(self) -> Iterator:
        yield from self.db.execute("SELECT domain, schema, hash FROM platform.config_content").fetchall()

    def __len__(self) -> int:
        return self.db.execute("SELECT count(*) FROM platform.config_content").fetchone()[0]


def save(db: Connection, rec: Record, contents: MutableMapping) -> None:
    """Also since when a change waits, which the Record doesn't have: the device's reconnecting, after which the change goes
    with another number, doesn't begin it anew, nor does another change that is asked for meanwhile."""
    db.execute("UPDATE platform.device SET config_limits = %s, config_life = %s WHERE serial = %s",
               (Jsonb(rec.limits) if rec.limits is not None else None, rec.life, rec.serial))
    names = set(rec.view) | set(rec.status) | set(rec.desired) | set(rec.pending) | set(rec.seq) | set(rec.n) \
        | set(rec.bases) | set(rec.contradicted) | set(rec.taken_back)
    waited = {d: (n, since, told) for d, n, since, told in db.execute(
        "SELECT domain, pending_n, waits_since, waits_told FROM platform.config_domain WHERE serial = %s "
        "AND pending_n IS NOT NULL", (rec.serial,))}
    rows = []
    for d in sorted(names):
        schema = hash_ = None
        if d in rec.desired:
            schema, content = rec.desired[d]
            hash_ = _hash(content)
            contents[(d, schema, hash_)] = content
        sent = rec.pending.get(d)
        n, since, told = waited.get(d, (None, None, False))
        if sent is None or n is None or rec.view[d]["n"] == n:
            since, told = None, False       # nothing waits, or not what waited before: the device took that
        rows.append((rec.serial, d, rec.status.get(d), rec.seq.get(d),
                     Jsonb(to_json(rec.view[d])) if d in rec.view else None, schema, hash_, rec.n.get(d, 0),
                     sent and sent["n"], sent and list(sent["expect"]), sent and dcbor.encode(sent["msg"]),
                     d in rec.bases, rec.contradicted.get(d), rec.taken_back.get(d), sent is not None, since, told))
    with db.cursor() as c:
        c.execute("DELETE FROM platform.config_base WHERE serial = %s", (rec.serial,))
        c.execute("DELETE FROM platform.config_domain WHERE serial = %s", (rec.serial,))
        c.executemany("INSERT INTO platform.config_domain (serial, domain, status, seq, reported, desired_schema, "
                      "desired_hash, last_n, pending_n, pending_expect, pending_msg, base_known, contradicted_n, "
                      "taken_back_n, waits_since, waits_told) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
                      "CASE WHEN %s THEN coalesce(%s, now()) END, %s)", rows)
        c.executemany("INSERT INTO platform.config_base VALUES (%s, %s, %s, %s, %s)",
                      [(rec.serial, d, n, s, h) for d, b in rec.bases.items() for n, (s, h) in b.items()])
        for life in sorted(rec.lives | {NO_LIFE if rec.life is None else rec.life}, key=lambda x: x == rec.life):
            lost = rec.lost if life == (rec.life or NO_LIFE) else 0
            c.execute("INSERT INTO platform.config_life (serial, life, lost) VALUES (%s, %s, %s) ON CONFLICT "
                      "(serial, life) DO UPDATE SET lost = greatest(platform.config_life.lost, excluded.lost)",
                      (rec.serial, life, lost))
        # The device's audit is only added to; a life before keeps its own.
        c.executemany("INSERT INTO platform.config_edit VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                      [(rec.serial, rec.life or NO_LIFE, seq, Jsonb(to_json(e))) for seq, e in rec.audit.items()])


def load(db: Connection, serial: str, contents: MutableMapping, product: str = "") -> Record:
    limits, life = db.execute("SELECT config_limits, config_life FROM platform.device WHERE serial = %s",
                              (serial,)).fetchone()
    rec = Record(serial, product, limits=limits, life=life)
    for (d, status, seq, reported, schema, hash_, last_n, n, expect, msg, base_known, contradicted, back) in db.execute(
            "SELECT domain, status, seq, reported, desired_schema, desired_hash, last_n, pending_n, pending_expect, "
            "pending_msg, base_known, contradicted_n, taken_back_n FROM platform.config_domain WHERE serial = %s "
            "ORDER BY domain", (serial,)):
        for kept, value in ((rec.status, status), (rec.seq, seq), (rec.contradicted, contradicted),
                            (rec.taken_back, back)):
            if value is not None:
                kept[d] = value
        if reported is not None:
            rec.view[d] = from_json(reported)
        if hash_ is not None:
            rec.desired[d] = (schema, contents[(d, schema, hash_)])
        if last_n:
            rec.n[d] = last_n
        if n is not None:
            rec.pending[d] = {"n": n, "expect": expect, "msg": dcbor.decode(msg)}
        if base_known:
            rec.bases[d] = {}
    for d, n, schema, hash_ in db.execute("SELECT domain, n, schema, hash FROM platform.config_base WHERE serial = %s "
                                          "ORDER BY domain, n", (serial,)):
        rec.bases[d][n] = (schema, hash_)
    edits: dict[int, dict] = {}
    for of, seq, event in db.execute("SELECT life, seq, event FROM platform.config_edit WHERE serial = %s "
                                    "ORDER BY life, seq", (serial,)):
        edits.setdefault(of, {})[seq] = from_json(event)
    for of, lost in db.execute("SELECT life, lost FROM platform.config_life WHERE serial = %s ORDER BY seen", (serial,)):
        if of != NO_LIFE:
            rec.lives.add(of)
        if of == (life or NO_LIFE):
            rec.audit, rec.lost = edits.get(of, {}), lost
        elif of in edits or lost:
            rec.past_audit.append((edits.get(of, {}), lost))
    return rec


def _hash(content: bytes) -> bytes:
    from recon import h
    return h(content)
