"""The site's own program, beside its gateway (docs/site.md, section 4). It gives the site's broker its rules from the list that
the cloud sent the gateway, and nothing else: who isn't on it can say nothing and hear nothing. And it tells the cloud what only
the site can see. FOR DEMONSTRATION ONLY.

It keeps no rules of its own. When the broker is gone, or answers what it shouldn't, this program ends and is started again: it
then asks the broker what it has, and makes that what the last list says."""

from __future__ import annotations

import json
import logging
import os
import queue
import signal
import sys
import threading
import time
from pathlib import Path

import dcbor
import paho.mqtt.client as mqtt
from recon import h

from demo.contract import SERIAL, Invalid, cbor_as_json, check, read_cbor

SOCKET, LIST = "/run/site/mqtt.sock", Path("/site/site.cbor")
SECRETS, SEEN = Path("/run/secrets"), Path("/state/seen.json")
REPORT = Path("/run/site/seen.json")        # what the broker's log says: site_broker.py
STORE = Path("/say/store.cbor")          # what the store says of itself: site_store.py
STORE_S = 60                # one that has said nothing for as long stands still, and the cloud is told of none
CONTROL = "$CONTROL/dynamic-security/v1"
STATE = "d2c/site/state"
EVERY_S = 900               # a state at least this often: the cloud misses it after 40 minutes
SETTLES_S = 5               # and at most this often for who comes and goes
DOOR_S, DOOR_MOST = 86400, 1000     # who isn't on the list is remembered for a day
RULE_S = 1                  # a message that was refused so soon after a new rule for its device is no fault
AWAY_S = int(os.environ.get("AWAY_S", "300"))       # one on the list that isn't there for as long is named
MOST_LIST = 16384           # the forwarder's build takes no larger one
AT_ONCE = 50                # devices in one message to the broker
# What a device may send before it is released (the client's docs/site-contract.md, section 5).
LIMITED = ("register", "cfg/#", "health", "fw/get")

log = logging.getLogger("site")


# --- The broker's rules: a role for each device, which has its name ---------------------

def role(serial: str, released: bool) -> dict:
    def acl(kind: str, topic: str) -> dict:
        return {"acltype": kind, "topic": topic, "priority": 0, "allow": True}
    return {"rolename": f"d:{serial}", "acls": [
        *(acl("publishClientSend", f"d2c/{serial}/{t}") for t in (("#",) if released else LIMITED)),
        acl("subscribePattern", f"c2d/{serial}/#"), acl("publishClientReceive", f"c2d/{serial}/#")]}


def rules_of(roles: list[dict]) -> dict[str, bool]:
    """Whom the broker lets in, as role() made it: is each released?"""
    return {r["rolename"][2:]: any(a["topic"].startswith("d2c/") and a["topic"].endswith("/#") and a["topic"].count("/") == 2
                                   for a in r["acls"]) for r in roles if r["rolename"].startswith("d:")}


def ends(serial: str) -> dict:
    """To write a client's role again is what ends its connection. It comes back then, and registers anew."""
    return {"command": "modifyClient", "username": serial, "roles": [{"rolename": f"d:{serial}"}]}


def changes(old: dict[str, bool], new: dict[str, bool]) -> list[list[dict]]:
    """The commands for each device whose rights change: first those that lose some, and with that their connection. One that
    comes on the list keeps it: until it is answered, it sends its registration again and again, at least every 5 minutes."""
    gone, less, more = [], [], []
    for serial in sorted(old.keys() | new.keys()):
        had, gets = old.get(serial), new.get(serial)
        name = f"d:{serial}"
        if gets is None:
            gone.append([{"command": "deleteClient", "username": serial}, {"command": "deleteRole", "rolename": name}])
        elif had is None:
            more.append([{"command": "createRole", **role(serial, gets)},
                         {"command": "createClient", "username": serial, "roles": [{"rolename": name}]}])
        elif had and not gets:
            less.append([{"command": "modifyRole", **role(serial, gets)}, ends(serial)])
        elif gets and not had:
            more.append([{"command": "modifyRole", **role(serial, gets)}])
    return gone + less + more


def rights(content: bytes) -> dict[str, bool]:
    """The devices on a list, and whether each is released. ValueError: it isn't a list."""
    body = read_cbor(content, MOST_LIST)
    check("recon/domains/site", body)
    if not body:
        raise Invalid("an empty list")
    return {serial: d.get("released", False) for serial, d in body["devices"].items()}


# --- Who comes and goes, and what is refused ---------------------------------------------

class Seen:
    """What the cloud can't see, from the broker's log. Kept in a file, but for what was refused: a broker or a program that
    starts again must not make a device look new, or gone."""

    def __init__(self, file: Path = SEEN, clock=time.time):
        self.file, self.clock = file, clock
        self.came: dict[str, list] = {}             # as in site_broker.py's report, the last that we had
        self.door: dict[str, list[float]] = {}      # not on the list and came all the same: when first, and last
        self.gone: dict[str, list] = {}             # on the list and not there: when it was last, if ever, and since when
        self.denied: dict[str, list] | None = None  # as in the report. None: there was none since we started
        self.given: dict[str, float] = {}           # when the broker last got a rule for each
        self.count, self.last = 0, []               # of those on the list, and whose they were: the newest first
        try:
            kept = json.loads(file.read_text())
            self.came, self.door, self.gone = kept["came"], kept["door"], kept["gone"]
        except (OSError, ValueError, KeyError):
            pass

    @property
    def here(self) -> set[str]:
        return {s for s, (_, went) in self.came.items() if went is None}

    def hear(self, report: dict, listed) -> bool:
        """A new report. Whether the cloud should know at once."""
        now, before, news = self.clock(), self.here, False
        old, self.came = self.came, {s: t for s, t in report["came"].items() if SERIAL.fullmatch(s)}
        for serial, (came, _) in self.came.items():
            if serial not in listed and came != old.get(serial, [None])[0]:
                self.door[serial] = [self.door.get(serial, [came])[0], came]
                news = True
                log.info("%s came, and isn't on the list", serial)
        for serial in before - self.came.keys():        # a broker that has just started
            self.gone[serial] = [now, now]
        here = self.here
        for serial in sorted(before ^ here):
            log.info("%s is %s", serial, "here" if serial in here else "gone")
        for serial, (n, at) in report["denied"].items():    # the newest is last
            more = n - (self.denied or {}).get(serial, [0])[0]
            # Not what a healthy device sends before the broker has its rule, as after a power cut, or just as it is held.
            if self.denied is not None and more > 0 and serial in listed and at > self.given.get(serial, 0) + RULE_S:
                news |= serial not in self.last
                self.count += more
                self.last = [serial, *(s for s in self.last if s != serial)][:8]
        self.denied = report["denied"]
        self.listed(listed)
        return news or before != here

    def listed(self, serials) -> None:
        """Whoever is on the list isn't at the door, and nobody else is missed."""
        now, here = self.clock(), self.here
        self.door = {s: t for s, t in self.door.items() if s not in serials}
        self.gone = {s: [self.came[s][1]] * 2 if s in self.came else self.gone.get(s, [None, now])
                     for s in serials if s not in here}
        self.keep()

    def keep(self) -> None:
        now = self.clock()
        newest = sorted(((s, t) for s, t in self.door.items() if now - t[1] < DOOR_S), key=lambda x: -x[1][1])
        self.door = dict(newest[:DOOR_MOST])
        new = self.file.with_suffix(".new")
        new.write_text(json.dumps({"came": self.came, "door": self.door, "gone": self.gone}))
        new.replace(self.file)

    def away(self) -> list[tuple[str, float | None]]:
        """Those that never came first, and then the one that has been away longest."""
        now = self.clock()
        return [(s, last) for s, (last, since) in sorted(self.gone.items(), key=lambda x: (x[1][0] is not None, x[1][1]))
                if now - since >= AWAY_S]

    def state(self, uses: bytes | None, listed, store: dict | None = None) -> dict:
        """As the client's schema site/state has it. `store`: what it says of itself, and which settings it uses."""
        now = self.clock()

        def ago(t: float) -> int:
            return max(0, int(now - t))
        devices: dict = {"connected": len(self.here & set(listed))}
        door, away = list(self.door.items()), self.away()
        if door:
            devices["refused"] = [{"serial": s, "since_s": ago(first), "last_s": ago(last)} for s, (first, last) in door[:32]]
        if away:
            devices["away"] = [{"serial": s} | ({} if last is None else {"last_s": ago(last)}) for s, last in away[:32]]
        for what, those in (("refused_more", door), ("away_more", away)):
            if len(those) > 32:
                devices[what] = len(those) - 32
        if self.denied is not None:         # otherwise we can't tell, which isn't the same as none
            devices["denied"] = {"count": self.count} | ({"last": self.last} if self.last else {})
        return {"v": 1, "at": int(now * 1000), "list": uses and h(uses), "devices": devices} | (store or {})


def of_the_store(file: Path = STORE, clock=time.time) -> dict | None:
    """Its last word. None: there is no store, it stands still, or it says what it shouldn't."""
    try:
        with open(file, "rb") as f:
            if clock() - os.fstat(f.fileno()).st_mtime > STORE_S:
                return None
            said = read_cbor(f.read(4097), 4096)
        said = {"readings": said["readings"], "store": said["store"]}
        check("site/state", cbor_as_json({"v": 1, "at": None, "list": None, "devices": {"connected": 0}} | said))
        return said
    except FileNotFoundError:
        return None
    except (ValueError, KeyError, TypeError) as e:
        log.error("the store says what it shouldn't: %s", e)
        return None


def matters(said: dict | None) -> tuple:
    """What the cloud should know at once, and not with the next state."""
    if said is None:
        return ()
    s = said["store"]
    return said["readings"], s["store"], s["set_aside"], *s["dropped"].values()


# --- The connection to the broker ----------------------------------------------------------

class Broker:
    def __init__(self, name: str, password: str):
        self.answers: queue.Queue[dict] = queue.Queue()
        self.ready, self.lost = threading.Event(), threading.Event()
        c = self.mqtt = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, name, protocol=mqtt.MQTTv5, transport="unix")
        c.username_pw_set(name, password)
        c.on_connect = lambda c, _u, _f, reason, _p: (
            self.lost.set() if reason.is_failure else c.subscribe(f"{CONTROL}/response", 1))
        c.on_subscribe = lambda _c, _u, _m, reasons, _p: (self.lost if any(r.is_failure for r in reasons) else self.ready).set()
        c.on_disconnect = lambda *_: self.lost.set()
        c.on_message = self._message
        c.on_publish = lambda _c, _u, mid, reason, _p: self.taken.put((mid, reason.value))
        self.taken: queue.Queue[tuple[int, int]] = queue.Queue()

    def _message(self, _client, _userdata, message) -> None:
        self.answers.put(json.loads(message.payload))

    def open(self) -> None:
        self.mqtt.connect(SOCKET, 1)
        self.mqtt.loop_start()
        end = time.monotonic() + 10
        while not self.ready.wait(0.1):
            if self.lost.is_set() or time.monotonic() > end:
                raise SystemExit("the broker doesn't let this program in")

    def close(self) -> None:
        self.mqtt.disconnect()
        self.mqtt.loop_stop()

    def do(self, commands: list[dict]) -> list[dict]:
        self.mqtt.publish(CONTROL, json.dumps({"commands": commands}), 1)
        try:
            answers = self.answers.get(timeout=30)["responses"]
        except queue.Empty:
            raise SystemExit("the broker doesn't answer") from None
        if wrong := [a for a in answers if "error" in a]:
            raise SystemExit(f"the broker refused a rule: {wrong}")
        return answers

    def rules(self) -> dict[str, bool]:
        return rules_of(self.do([{"command": "listRoles", "verbose": True, "count": -1, "offset": 0}])[0]["data"]["roles"])

    def tell(self, body: bytes) -> bool:
        """Whether anybody takes it: the forwarder, which may not have come yet, or have no rules."""
        mid = self.mqtt.publish(STATE, body, 1).mid
        end = time.monotonic() + 5
        while time.monotonic() < end and not self.lost.is_set():
            try:
                got, reason = self.taken.get(timeout=0.5)
            except queue.Empty:
                continue
            if got == mid:
                return reason == 0
        return False


class Site:
    def __init__(self, broker: Broker, seen: Seen, file: Path = LIST):
        self.broker, self.seen, self.file = broker, seen, file
        self.read = self.heard = None       # which files they were, as a new one with the same content counts too
        self.uses: bytes | None = None
        self.has = broker.rules()
        self.due = self.sent = 0.0
        self.store: dict | None = None
        self.away: set[str] = set()         # whom the last state named as away, or would have

    def look(self) -> None:
        """A new list, if there is one."""
        try:
            with open(self.file, "rb") as f:
                s = os.fstat(f.fileno())
                if (s.st_ino, s.st_mtime_ns) == self.read:
                    return
                self.read, content = (s.st_ino, s.st_mtime_ns), f.read(MOST_LIST + 1)
            new = rights(content)
        except FileNotFoundError:
            return
        except ValueError as e:
            log.error("this list can't be used, and the last one goes on: %s", e)
            return
        todo, differ = changes(self.has, new), {s for s in new if self.has.get(s) != new[s]}
        for i in range(0, len(todo), AT_ONCE):
            self.broker.do([c for commands in todo[i:i + AT_ONCE] for c in commands])
        self.has, self.uses = new, content
        self.seen.given |= dict.fromkeys(differ, self.seen.clock())
        self.seen.listed(new)
        self.due = 0
        log.info("the list %s: %d devices, %d of them released. Changed: %d", h(content).hex(), len(new), sum(new.values()),
                 len(todo))

    def hear(self) -> None:
        """What the broker's log says now."""
        try:
            with open(REPORT) as f:
                s = os.fstat(f.fileno())
                if (s.st_ino, s.st_mtime_ns) != self.heard:
                    self.heard = (s.st_ino, s.st_mtime_ns)
                    if self.seen.hear(json.load(f), self.has):
                        self.soon()
        except FileNotFoundError:
            pass
        before, self.store = self.store, of_the_store()
        if matters(self.store) != matters(before):
            self.soon()
        away = {s for s, _ in self.seen.away()}
        if away != self.away:
            self.away = away
            self.soon()

    def soon(self) -> None:
        self.due = min(self.due, self.sent + SETTLES_S)

    def tell(self) -> None:
        now = time.monotonic()
        if now < self.due:
            return
        body = dcbor.encode(self.seen.state(self.uses, self.has, self.store))
        self.sent = now
        self.due = now + (EVERY_S if self.broker.tell(body) else 1)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s", stream=sys.stdout)
    stopping = threading.Event()
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *_: stopping.set())
    broker = Broker(*((SECRETS / f).read_text() for f in ("name", "password")))
    while not stopping.is_set():
        try:
            broker.open()
            break
        except OSError as e:
            log.info("the broker isn't there yet: %s", e)
            broker.lost.clear()
            stopping.wait(1)
    if stopping.is_set():
        return
    site = Site(broker, Seen())
    while not stopping.is_set():
        site.look()
        site.hear()
        site.tell()
        broker.lost.wait(0.5)
        if broker.lost.is_set():
            raise SystemExit("the broker is gone: starting anew")
    broker.close()


if __name__ == "__main__":
    main()
