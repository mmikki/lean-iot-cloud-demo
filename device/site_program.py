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
import re
import signal
import sys
import threading
import time
from pathlib import Path

import dcbor
import paho.mqtt.client as mqtt
from recon import h

from demo.contract import SERIAL, Invalid, check, read_cbor

SOCKET, LIST = "/run/site/mqtt.sock", Path("/site/site.cbor")
SECRETS, SEEN = Path("/run/secrets"), Path("/state/seen.json")
CONTROL, LOG = "$CONTROL/dynamic-security/v1", "$SYS/broker/log/#"
STATE = "d2c/site/state"
EVERY_S = 900               # a state at least this often: the cloud misses it after 40 minutes
SETTLES_S = 5               # and at most this often for who comes and goes
DOOR_S, DOOR_MOST = 86400, 1000     # who isn't on the list is remembered for a day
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


# --- Who comes and goes, from the broker's own messages ----------------------------------

CAME = re.compile(r"\d+: New client connected from \S+ as (\S+) \(.*, u'(\S+)'\)\.")
WENT = re.compile(r"\d+: (?:Client|Bad socket read/write on client) (\S+?):? (?!already connected)\S.*")


def came_or_went(line: str) -> tuple[str, bool] | None:
    """The device, and whether it came. The broker takes both of its names from the certificate. Our own two have names
    that no device can have."""
    if m := CAME.fullmatch(line):
        return (m[2], True) if m[1] == m[2] and SERIAL.fullmatch(m[2]) else None
    if (m := WENT.fullmatch(line)) and SERIAL.fullmatch(m[1]):
        return m[1], False
    return None


class Seen:
    """Who is connected, and who isn't on the list and came all the same. Kept in a file, as the broker tells it only once."""

    def __init__(self, file: Path = SEEN, clock=time.time):
        self.file, self.clock = file, clock
        self.here: set[str] = set()
        self.door: dict[str, list[float]] = {}      # when it came first, and last
        try:
            kept = json.loads(file.read_text())
            self.here, self.door = set(kept["here"]), kept["door"]
        except (OSError, ValueError, KeyError):
            pass

    def note(self, serial: str, came: bool, listed: bool) -> None:
        if came:
            self.here.add(serial)
        else:
            self.here.discard(serial)
        if came and not listed:
            now = self.clock()
            self.door[serial] = [self.door.get(serial, [now])[0], now]
        self.keep()

    def listed(self, serials) -> None:
        for serial in self.door.keys() & set(serials):
            del self.door[serial]
        self.keep()

    def keep(self) -> None:
        now = self.clock()
        newest = sorted(((s, t) for s, t in self.door.items() if now - t[1] < DOOR_S), key=lambda x: -x[1][1])
        self.door = dict(newest[:DOOR_MOST])
        new = self.file.with_suffix(".new")
        new.write_text(json.dumps({"here": sorted(self.here), "door": self.door}))
        new.replace(self.file)

    def state(self, uses: bytes | None, listed) -> dict:
        """As the client's schema site/state has it."""
        now = self.clock()
        devices: dict = {"connected": len(self.here & set(listed))}
        door = list(self.door.items())
        if door:
            devices["refused"] = [{"serial": s, "since_s": max(0, int(now - first)), "last_s": max(0, int(now - last))}
                                  for s, (first, last) in door[:32]]
        if len(door) > 32:
            devices["refused_more"] = len(door) - 32
        return {"v": 1, "at": int(now * 1000), "list": uses and h(uses), "devices": devices}


# --- The connection to the broker ----------------------------------------------------------

class Broker:
    def __init__(self, name: str, password: str):
        self.answers: queue.Queue[dict] = queue.Queue()
        self.lines: queue.Queue[str] = queue.Queue()
        self.ready, self.lost = threading.Event(), threading.Event()
        c = self.mqtt = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, name, protocol=mqtt.MQTTv5, transport="unix")
        c.username_pw_set(name, password)
        c.on_connect = lambda c, _u, _f, reason, _p: self.lost.set() if reason.is_failure else c.subscribe(
            [(f"{CONTROL}/response", 1), (LOG, 0)])
        c.on_subscribe = lambda _c, _u, _m, reasons, _p: (self.lost if any(r.is_failure for r in reasons) else self.ready).set()
        c.on_disconnect = lambda *_: self.lost.set()
        c.on_message = self._message
        c.on_publish = lambda _c, _u, mid, reason, _p: self.taken.put((mid, reason.value))
        self.taken: queue.Queue[tuple[int, int]] = queue.Queue()

    def _message(self, _client, _userdata, message) -> None:
        if message.topic == f"{CONTROL}/response":
            self.answers.put(json.loads(message.payload))
        else:
            self.lines.put(message.payload.decode("utf-8", "replace"))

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
        self.read = None                    # which file it was, as a new one with the same content counts too
        self.uses: bytes | None = None
        self.has = broker.rules()
        if not self.has:                    # a broker that has just started: whoever was connected isn't
            seen.here.clear()
        self.due = self.sent = 0.0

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
        todo = changes(self.has, new)
        for i in range(0, len(todo), AT_ONCE):
            self.broker.do([c for commands in todo[i:i + AT_ONCE] for c in commands])
        self.has, self.uses = new, content
        self.seen.listed(new)
        self.due = 0
        log.info("the list %s: %d devices, %d of them released. Changed: %d", h(content).hex(), len(new), sum(new.values()),
                 len(todo))

    def hear(self, wait_s: float) -> None:
        end = time.monotonic() + wait_s
        while (left := end - time.monotonic()) > 0:
            try:
                got = came_or_went(self.broker.lines.get(timeout=left))
            except queue.Empty:
                return
            if got:
                serial, came = got
                self.seen.note(serial, came, serial in self.has)
                self.due = min(self.due, self.sent + SETTLES_S)
                log.info("%s %s%s", serial, "came" if came else "went", "" if serial in self.has else ", and isn't on the list")

    def tell(self) -> None:
        now = time.monotonic()
        if now < self.due:
            return
        body = dcbor.encode(self.seen.state(self.uses, self.has))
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
        site.tell()
        site.hear(0.5)
        if broker.lost.is_set():
            raise SystemExit("the broker is gone: starting anew")
    broker.close()


if __name__ == "__main__":
    main()
