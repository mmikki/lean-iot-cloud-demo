"""The site service (docs/site.md, section 5): the devices of a site, which reach the cloud through its gateway. It takes the
gateway's name off a message's topic and puts it on again, decides for whom a gateway may speak, and makes the list by which the
site lets its devices in. What a gateway says is its word, not a proof: nothing here gives a device a right because of it."""

from __future__ import annotations

import dataclasses
import logging
import os

import dcbor
from cloud import Cloud
from psycopg import Connection
from psycopg.types.json import Jsonb

from .contract import SERIAL, Invalid, cbor_as_json, check, read_cbor
from .fleet import HELD, LIFTED_AT
from .quiet import over

log = logging.getLogger("sites")
LIST = "site"               # the list's domain on a gateway, and in a topic the site itself in place of a device
SCHEMA = 1                  # the list's
MOST_STATE = 16384          # the forwarder's own limit
SETTLES_S = 60              # a list that isn't in use this long after we gave it is an alarm
NO_STATE_S = 2400           # the site program sends one every 15 minutes

NO_STORE_S = 60             # a site's state without a store, when it should have one: it may just be starting

# What a gateway carries (the client's docs/site-contract.md, section 2.1). The readings go one by one until the site has a store.
# The batches' rule is there from the beginning, and stays for what a store still has when a person has chosen one by one again.
ONE_BY_ONE = {"rules": [
    {"name": "register", "dir": "up", "from": "+/register", "to": "{1}/register"},
    {"name": "config", "dir": "up", "from": "+/cfg/#", "to": "{1}/cfg/{#}"},
    {"name": "health", "dir": "up", "from": "+/health", "to": "{1}/health"},
    {"name": "reply", "dir": "up", "from": "+/reply", "to": "{1}/reply"},
    {"name": "firmware", "dir": "up", "from": "+/fw/get", "to": "{1}/fw/get"},
    {"name": "check", "dir": "up", "from": "+/check", "to": "{1}/check"},
    {"name": "telemetry", "dir": "up", "from": "+/telemetry", "to": "{1}/telemetry"},
    {"name": "event", "dir": "up", "from": "+/event", "to": "{1}/event"},
    {"name": "state", "dir": "up", "from": "site/state", "to": "site/state"},
    {"name": "batch", "dir": "up", "from": "site/batch", "to": "site/batch"},
    {"name": "down", "dir": "down", "from": "#", "to": "{#}"}]}
BY_STORE = {"rules": [r for r in ONE_BY_ONE["rules"] if r["name"] not in ("telemetry", "event")]}
# What the store takes, and how long each may wait for others: normally, and while the site is live, as somebody is looking.
WAIT_S = int(os.environ.get("SITE_WAIT_S", "60"))
STORED = {"topics": {"+/telemetry": {"wait_ms": WAIT_S * 1000, "live_ms": 250}, "+/event": {"wait_ms": 250}}}

# A device that came by a gateway is as near as that is: nobody tells us whether it is connected at the site.
HERE = """
    UPDATE platform.device d SET online = w.here FROM (
        SELECT d.serial, g.online AND g.access = 'released' AND coalesce(gr.answer = 'stored', false)
            AND coalesce(g.site = d.site, false) AND d.access <> 'blocked' AS here
        FROM platform.device d JOIN platform.registration r ON r.id = d.registration
        JOIN platform.device g ON g.serial = r.via LEFT JOIN platform.registration gr ON gr.id = g.registration) w
    WHERE w.serial = d.serial AND d.online <> w.here"""


class Sites:
    def __init__(self, db: Connection, alarm, audit, one_device, store):
        """`one_device(serial)`: its configuration, to change (handlers.py). `store(gateway, new, old)`: what it says of its
        store (site_readings.py)."""
        self.db, self.alarm, self.audit, self.one_device, self.store = db, alarm, audit, one_device, store

    # --- For whom a gateway may speak -----------------------------------------------

    def speaks_for(self, gateway: str, parts: list[str]) -> bool:
        """`parts`: the topic behind `fwd/`. A device that isn't of its site is an alarm, and no more: one that has just been
        moved to another site still has messages on their way, so a healthy gateway can do it too."""
        if len(parts) < 2 or not SERIAL.fullmatch(parts[0]) or parts[0] == LIST:
            raise Invalid("nothing that a gateway may send")
        site = self.site_of(gateway)
        ours = site is not None and self.db.execute(
            "SELECT EXISTS (SELECT 1 FROM platform.device WHERE serial = %s AND site = %s AND NOT gateway)",
            (parts[0], site)).fetchone()[0]
        if not ours:
            self.alarm(self.db, gateway, "not_its_device", f"it sent {'/'.join(parts)[:200]}, and " + (
                "is no gateway of a site" if site is None else f"that is no device of its site, {site}") + ". It is dropped")
        return ours

    def site_of(self, gateway: str) -> str | None:
        row = self.db.execute("SELECT site::text FROM platform.device WHERE serial = %s AND gateway", (gateway,)).fetchone()
        return row and row[0]

    # --- The way to a device --------------------------------------------------------

    def routed(self, sends: list) -> list:
        """Each by the way that the device's newest registration came. The only place that knows of two ways."""
        out = []
        for s in sends:
            root, serial, rest = s.topic.split("/", 2)
            via, open_ = self.db.execute(
                "SELECT r.via::text, r.via IS NULL OR coalesce(g.site = d.site, false) FROM platform.device d "
                "LEFT JOIN platform.registration r ON r.id = d.registration LEFT JOIN platform.device g ON g.serial = r.via "
                "WHERE d.serial = %s", (serial,)).fetchone() or (None, True)
            if not open_:
                log.info("nothing to %s: it has left the site of %s", serial, via)
            else:
                out.append(s if via is None else dataclasses.replace(s, topic=f"{root}/{via}/fwd/{serial}/{rest}"))
        return out

    def moved(self, serial: str) -> bool:
        """Whether it came by a gateway that isn't its site's any more. It must register again then, by its new way."""
        return self.db.execute(
            "UPDATE platform.device d SET online = false FROM platform.registration r, platform.device g WHERE d.serial = %s "
            "AND r.id = d.registration AND g.serial = r.via AND d.site IS DISTINCT FROM g.site RETURNING 1",
            (serial,)).fetchone() is not None

    # --- The list -------------------------------------------------------------------

    def step(self) -> list:
        """The lists, where something in them has changed: many changes together make one. And who is connected."""
        self.db.execute(HERE)
        sends = []
        for gateway, site, has in self.db.execute(
                "SELECT d.serial::text, d.site::text, c.desired_hash FROM platform.device d LEFT JOIN platform.config_domain c "
                "ON c.serial = d.serial AND c.domain = %s WHERE d.gateway AND d.site IS NOT NULL AND d.access = 'released' "
                "ORDER BY d.serial", (LIST,)).fetchall():
            if has is None or has != _hash(self.list_of(site)):
                with self.db.transaction():
                    self.db.execute("SELECT 1 FROM platform.device WHERE serial = %s FOR UPDATE", (gateway,))
                    with self.one_device(gateway) as cloud:
                        self.give(cloud, gateway, site)
                sends += cloud.sends(gateway)
        return sends + self.ways()

    def ways(self) -> list:
        """How each site's readings come. From one by one to a store: first the store takes them, and only when it says so does
        the forwarder leave them. The other way round to go back. So a few may come twice, and none is lost. And until when the
        site is live: that ends at the site by itself, so nothing is sent for it."""
        sends = []
        for gateway, wants, live, has_store, uses, fwd, fwd_has, stored, content in self.db.execute(
                "SELECT d.serial::text, s.by_store, extract(epoch FROM s.live_until)::bigint, "
                "coalesce(t.body ? 'store', false), t.body->>'readings', f.desired_hash, "
                "f.status = 'ok', r.desired_hash, c.bytes "
                "FROM platform.device d JOIN platform.site s ON s.name = d.site "
                "JOIN platform.site_state t ON t.gateway = d.serial "
                "JOIN platform.config_domain f ON f.serial = d.serial AND f.domain = 'fwd' "
                "LEFT JOIN platform.config_domain r ON r.serial = d.serial AND r.domain = 'readings' "
                "LEFT JOIN platform.config_content c "
                "ON (c.domain, c.schema, c.hash) = (r.domain, r.desired_schema, r.desired_hash) "
                "WHERE d.gateway AND d.access = 'released' ORDER BY d.serial").fetchall():
            left = {"topics": {f"{gateway}/telemetry": {"wait_ms": 5000}}}  # no device's: an empty one changes nothing
            takes = _ours(content)                                          # not a person's
            wanted, want = STORED | ({"live_until": live} if live else {}), {}
            begins = has_store and stored in (None, _hash(left)) and fwd == _hash(ONE_BY_ONE)
            if wants:
                if begins or (takes and stored != _hash(wanted)):
                    want["readings"] = wanted
                elif takes and uses == stored.hex() and fwd == _hash(ONE_BY_ONE):
                    want["fwd"] = BY_STORE
            elif fwd == _hash(BY_STORE):
                want["fwd"] = ONE_BY_ONE
            elif fwd_has and takes:
                want["readings"] = left
            for domain, content in want.items():
                with self.db.transaction():
                    self.db.execute("SELECT 1 FROM platform.device WHERE serial = %s FOR UPDATE", (gateway,))
                    with self.one_device(gateway) as cloud:
                        cloud.desire(gateway, domain, 1, content)
                    if domain == "readings" and not takes:      # what the store said before doesn't count: it took none until now
                        self.db.execute("UPDATE platform.site_state SET body = body - 'readings' WHERE gateway = %s", (gateway,))
                sends += cloud.sends(gateway)
        return sends

    def live(self, gateway: str, minutes: int) -> str | None:
        """Its site's readings within a second, for so long. 0: no more. Otherwise why it can't be."""
        site, by_store, content = self.db.execute(
            "SELECT s.name::text, s.by_store, c.bytes FROM platform.device d JOIN platform.site s ON s.name = d.site "
            "LEFT JOIN platform.config_domain r ON r.serial = d.serial AND r.domain = 'readings' "
            "LEFT JOIN platform.config_content c ON (c.domain, c.schema, c.hash) = (r.domain, r.desired_schema, r.desired_hash) "
            "WHERE d.serial = %s", (gateway,)).fetchone()
        if minutes == 0:            # one that has passed stays: the gateway needs no change for it
            self.db.execute("UPDATE platform.site SET live_until = NULL WHERE name = %s AND live_until > now()", (site,))
            return None
        if not _ours(content):
            one_by_one = not by_store or content is None
            return "Its readings come one by one, each at once" if one_by_one else "Its readings have settings made by hand"
        self.db.execute("UPDATE platform.site SET live_until = date_trunc('second', now()) + make_interval(mins => %s) "
                        "WHERE name = %s", (minutes, site))
        return None

    def list_of(self, site: str) -> dict:
        """A device that is shut out isn't in it. A new or a held one is, without a release, and each while the fleet is held."""
        gateways, devices = {}, {}
        for serial, gateway, released in self.db.execute(
                f"SELECT serial::text, gateway, access = 'released' AND NOT {HELD} FROM platform.device "
                "WHERE site = %s AND access <> 'blocked'", (site,)):
            if gateway:
                gateways[serial] = {}
            else:
                devices[serial] = {"released": True} if released else {}
        return {"site": site, "gateways": gateways, "devices": devices}

    def give(self, cloud: Cloud, gateway: str, site: str) -> None:
        """What we want the gateway to have. If somebody must decide about the domain first, it goes after that."""
        new, old = self.list_of(site), cloud.devices[gateway].desired.get(LIST)
        check(f"recon/domains/{LIST}", new)
        try:
            cloud.desire(gateway, LIST, SCHEMA, new)
        except ValueError as e:
            self._once(gateway, "site_list", f"its list can't be sent: {e}")
            return
        less = _released(old[1]) - _released(dcbor.encode(new)) if old else set()
        self.db.execute("UPDATE platform.device SET unlisted_at = now() WHERE serial = ANY(%s)", (list(less),))
        self.db.execute("INSERT INTO platform.site_state (gateway) VALUES (%s) "
                        "ON CONFLICT (gateway) DO UPDATE SET list_at = now()", (gateway,))
        self.audit(self.db, "worker", "list_made", gateway, site=site, devices=len(new["devices"]),
                   released=sum(1 for d in new["devices"].values() if d))

    def lets_in(self, serial: str, gateway: str) -> bool:
        """Whether the site uses a list that has this device released, as its state says. Not one from before a list that
        took the release back: the site may not have heard of that yet."""
        row = self.db.execute(
            "SELECT c.bytes FROM platform.site_state s JOIN platform.device g ON g.serial = s.gateway "
            "JOIN platform.device d ON d.serial = %s AND d.site = g.site "
            "JOIN platform.config_content c ON c.domain = %s AND c.schema = %s AND c.hash = decode(s.body->>'list', 'hex') "
            "WHERE s.gateway = %s AND (d.unlisted_at IS NULL OR s.received_at > d.unlisted_at)",
            (serial, LIST, SCHEMA, gateway)).fetchone()
        return row is not None and serial in _released(row[0])

    # --- The site's state ------------------------------------------------------------

    def state(self, gateway: str, payload: bytes) -> list[str]:
        """Keeps it, and returns the devices that may have waited for it."""
        if self.site_of(gateway) is None:
            raise Invalid("a site's state, from no gateway of one")
        body = cbor_as_json(read_cbor(payload, MOST_STATE))
        check("site/state", body)
        if denied := body["devices"].get("denied"):
            self.denied(gateway, denied["count"], denied.get("last", []))
        row = self.db.execute("SELECT body->'store' FROM platform.site_state WHERE gateway = %s", (gateway,)).fetchone()
        self.store(gateway, body.get("store"), row and row[0])
        self.db.execute("INSERT INTO platform.site_state (gateway, received_at, body) VALUES (%s, clock_timestamp(), %s) "
                        "ON CONFLICT (gateway) DO UPDATE SET received_at = excluded.received_at, body = excluded.body",
                        (gateway, Jsonb(body)))
        over(self.db, [gateway], "no_site_state", "heard again")
        if "store" in body:
            over(self.db, [gateway], "no_store", "it is there again")
        # Ours is the newest one, also if it is too large to be sent: then the site still uses the one before.
        if body["list"] == _hash(self.list_of(self.site_of(gateway))).hex():
            over(self.db, [gateway], "site_list", "it uses our list now")
        return [s for s, in self.db.execute(
            "SELECT d.serial::text FROM platform.device d JOIN platform.registration r ON r.id = d.registration "
            "WHERE r.via = %s AND r.answer = 'hold' AND d.access = 'released' ORDER BY d.serial", (gateway,))]

    def denied(self, gateway: str, count: int, last: list[str]) -> None:
        """The site's broker refused messages of the site's own devices. The count begins again with the site's program. As the
        alarm is the gateway's word, it holds nobody."""
        row = self.db.execute("SELECT (body->'devices'->'denied'->>'count')::bigint FROM platform.site_state WHERE gateway = %s",
                              (gateway,)).fetchone()
        before = row and row[0] or 0
        if more := count - before if count >= before else count:
            self.alarm(self.db, gateway, "denied_at_site", f"its site's broker refused {more} messages of the site's devices, "
                       f"by a topic that they may not use. The latest: {', '.join(last) or 'not said'}. Such a device is "
                       "faulty, or somebody else's now")

    def look(self) -> None:
        """The gateway is connected, but the site doesn't do what we want, or its program stands still. While the fleet is held it
        can't tell us."""
        for gateway, silent, uses in self.db.execute(
                f"SELECT g.serial::text, greatest(s.received_at, s.list_at, r.received_at, {LIFTED_AT}) "
                "< now() - make_interval(secs => %s), "
                "s.body->>'list' FROM platform.site_state s JOIN platform.device g ON g.serial = s.gateway "
                "JOIN platform.registration r ON r.id = g.registration "
                "LEFT JOIN platform.config_domain c ON c.serial = g.serial AND c.domain = %s "
                f"WHERE g.online AND g.access = 'released' AND NOT {HELD} "
                f"AND (greatest(s.received_at, s.list_at, r.received_at, {LIFTED_AT}) "
                "< now() - make_interval(secs => %s) OR (s.body IS NOT NULL AND s.body->>'list' IS DISTINCT FROM "
                f"encode(c.desired_hash, 'hex') AND greatest(s.list_at, r.received_at, {LIFTED_AT}) "
                "< now() - make_interval(secs => %s)))",
                (NO_STATE_S, LIST, NO_STATE_S, SETTLES_S)).fetchall():
            if silent:
                self._once(gateway, "no_site_state", f"it is connected, and has said nothing of its site for {NO_STATE_S // 60} "
                                                     "minutes: does the site's program run?")
            else:
                self._once(gateway, "site_list", f"its site uses another list than ours ({uses or 'none'}), {SETTLES_S} s "
                                                 "after it could have ours. Who is let in there isn't what we think")

        for gateway, in self.db.execute(
                "SELECT g.serial::text FROM platform.site_state s JOIN platform.device g ON g.serial = s.gateway "
                "JOIN platform.config_domain f ON f.serial = g.serial AND f.domain = 'fwd' AND f.desired_hash = %s "
                f"WHERE g.online AND g.access = 'released' AND NOT {HELD} AND s.body IS NOT NULL AND NOT s.body ? 'store' "
                "AND s.received_at < now() - make_interval(secs => %s)", (_hash(BY_STORE), NO_STORE_S)).fetchall():
            self._once(gateway, "no_store", "its site's store stands still, or is gone. The site's broker keeps 10,000 readings "
                                            "in its memory, and drops the rest. Start it again, or let them go one by one")

    def _once(self, gateway: str, kind: str, detail: str) -> None:
        """Counted once for as long as it lasts, though we look every few seconds. One that was over begins anew."""
        if self.db.execute("SELECT 1 FROM platform.alarm WHERE serial = %s AND kind = %s AND closed_at IS NULL "
                           "AND NOT starts_with(detail, 'Over, ')", (gateway, kind)).fetchone() is None:
            self.alarm(self.db, gateway, kind, detail)


def _hash(content: dict) -> bytes:
    from recon import h
    return h(dcbor.encode(content))


def _ours(content: bytes | None) -> bool:
    """Whether these are the settings by which a store takes the readings, live or not, and nobody else's."""
    body = dcbor.decode(content) if content else {}
    return body.get("topics") == STORED["topics"]


def _released(content: bytes) -> set[str]:
    """Those whom a list releases. It may be one that was made on site: anything can be in it."""
    try:
        devices = dcbor.decode(content)["devices"]
        return {s for s, d in devices.items() if d.get("released") is True}
    except (ValueError, KeyError, TypeError, AttributeError):
        return set()
