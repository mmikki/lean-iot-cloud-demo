"""A device in Python, NOT the client: the client's own proof of concept's
device, given a connection. It is here for one thing the reference
application doesn't do: a technician's local edits, so that the demo can show
drift and conflicts. The tests use the same class to be a device that does
what a real one wouldn't. FOR DEMONSTRATION ONLY.

    python device/model_device.py           run it
    python device/model_device.py edit 30   a technician sets its telemetry's interval, on site
"""

import json
import logging
import os
import queue
import secrets
import signal
import ssl
import sys
import threading
import time
from pathlib import Path

import dcbor
import paho.mqtt.client as mqtt
import recon
from device import Device
from recon import LicensingServer, licence_verifier

EDIT = Path("/tmp/edit")
log = logging.getLogger("model")
AGAIN_S = 2         # after a refused subscription

# The model knows no such domain. A test gives it one, to be a device that could report its health.
recon.schema("health", 1, {"interval_s": (int, False)})


class ModelDevice:
    def __init__(self, serial: str, tls: ssl.SSLContext, host="emqx", port=8883, more: tuple[str, ...] = ()):
        self.serial = serial
        self.licences = LicensingServer()
        self.core = Device(serial, dict.fromkeys(("telemetry", "mqtt", "debug", *more), 1),
                           licence_verifier(self.licences.public))
        self.core.manufacture(None)
        self.life = secrets.randbits(32) | 1
        self.lock = threading.RLock()
        self.answer = None                  # the registration's: stored, hold or refused
        self.req = self.registered_as = self.heard = None
        self.commands: queue.Queue[dict] = queue.Queue()
        self.orders: queue.Queue[dict] = queue.Queue()      # maintenance: this model does none
        self.pieces: queue.Queue[tuple[str, bytes]] = queue.Queue()
        self.connections: queue.Queue[int] = queue.Queue()
        self.ends: queue.Queue[int] = queue.Queue()
        self.reply_to_commands = True
        self.connection = 0                 # its number, so that a late try isn't for the next one
        self.checked = None                 # the last answer to a check
        self.on_answer = lambda word: None
        c = self.mqtt = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, serial, protocol=mqtt.MQTTv5)
        c.tls_set_context(tls)
        c.reconnect_delay_set(1, 30)
        c.on_connect, c.on_message = self._connected, self._message
        c.on_subscribe = self._subscribed
        c.on_disconnect = lambda _c, _u, _f, rc, _p: self._gone(rc.value)
        self.address = host, port

    def start(self) -> None:
        self.mqtt.connect(*self.address, clean_start=True)
        self.mqtt.loop_start()

    def stop(self) -> None:
        self.mqtt.disconnect()
        self.mqtt.loop_stop()
        with self.lock:
            self.core.disconnect()

    def _connected(self, _client, _userdata, _flags, reason, _properties) -> None:
        self.connections.put(reason.value)
        log.info("connected: %s", reason)
        self.connection += 1
        if not reason.is_failure:
            self._subscribe(self.connection)

    def _subscribe(self, connection: int) -> None:
        if connection == self.connection and self.mqtt.is_connected():
            self.mqtt.subscribe(f"c2d/{self.serial}/#", 1)

    def _subscribed(self, _client, _userdata, _mid, reasons, _properties) -> None:
        """The broker refuses it while the database is away, as it can't read its rules. The connection goes on, so without
        asking again the device would hear nothing until its next one."""
        if not any(r.is_failure for r in reasons):
            return self._begin()
        log.warning("the broker refuses its subscription: %s", reasons[0])
        again = threading.Timer(AGAIN_S, self._subscribe, (self.connection,))
        again.daemon = True
        again.start()

    def _gone(self, reason: int) -> None:
        self.ends.put(reason)
        log.info("disconnected: reason %s", reason)
        with self.lock:
            self.answer = None
            self.core.disconnect()
            self.core.out.clear()

    def _begin(self) -> None:
        with self.lock:
            self.answer = None
            self.core.connect()
            self._flush()

    def publish(self, rest: str, payload, qos=0) -> None:
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.mqtt.publish(f"d2c/{self.serial}/{rest}", body, qos)

    def registration(self, config: dict, **changed) -> dict:
        self.req = secrets.token_hex(4)
        return {"v": 1, "req": self.req, "serial": self.serial, "app": {"version": "1.0.0"},
                "client": {"version": "0.0.0", "tls": "1.3", "mqtt": "5", "max_packet": 4096},
                "platform": {"model": "python-model"}, "config": {"model": "recon", **config}, **changed}

    def _flush(self) -> None:
        """The registration alone, until it is answered: as the real client. If it
        is lost, and the full report behind it arrives, the cloud takes the report
        for the connection before, and waits for one that never comes."""
        waiting = []
        for kind, message in self.core.out:
            if kind == "register":
                self.registered_as = self.registration(message["config"])
                self.publish("register", self.registered_as)
            elif self.answer not in ("stored", "hold"):
                waiting.append((kind, message))
            else:
                if kind in ("state", "audit"):
                    message = {**message, "life": self.life}
                self.publish(f"cfg/{kind}", dcbor.encode(message))
        self.core.out[:] = waiting

    def _message(self, _client, _userdata, message) -> None:
        kind = message.topic.split("/", 2)[2]
        with self.lock:
            if kind == "register/ack":
                answer = json.loads(message.payload)
                if self.answer is not None and self.heard == (answer["req"], answer["result"]):
                    return              # the same word again
                self.heard = answer["req"], answer["result"]
                self.answer = answer["result"]
                log.info("the registration's answer: %s", self.answer)
                self.core.answered()
                self._flush()
                self.on_answer(self.answer)
            elif kind == "check/ack":
                self.checked = json.loads(message.payload)
            elif kind == "cmd":
                self._command(json.loads(message.payload))
            elif kind == "maint":
                self.orders.put(json.loads(message.payload))
            elif kind.startswith("fw/"):
                self.pieces.put((kind, message.payload))
            elif kind.startswith("cfg/"):
                self.core.receive(kind[4:], dcbor.decode(message.payload))
                self._flush()

    def _command(self, command: dict) -> None:
        self.commands.put(command)
        if self.reply_to_commands and self.answer == "stored":
            self.publish("reply", {"id": command["id"], "do": command.get("do"), "model": True})
        else:
            log.info("command %s gets no reply: the registration's answer is %s", command.get("id"), self.answer)

    def edit(self, domain: str, content: dict) -> str:
        """What a technician does on site, with a licence for it."""
        now = int(time.time())
        licence = self.licences.issue("DEMO-LICENCE", self.serial, [domain], now + 3600)
        with self.lock:
            result = self.core.local_edit(domain, dcbor.encode(content), licence, now)
            self._flush()
        return result

    def content(self, domain: str) -> dict:
        with self.lock:
            return dcbor.decode(self.core.flash["domains"][domain]["content"])

    def resend(self) -> None:
        """What isn't answered yet goes again: everything is at QoS 0. The
        registration goes until it is `stored`, as the real client's: a
        `stored` after a `hold` may be lost too."""
        with self.lock:
            if self.core.online and self.answer != "stored":
                self.publish("register", self.registered_as)
            if self.answer in ("stored", "hold") and self.core.resend():
                self._flush()


def tls_context(ca: str, cert: str, key: str) -> ssl.SSLContext:
    context = ssl.create_default_context(cafile=ca)
    context.load_cert_chain(cert, key)
    return context


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    secret = Path(os.environ.get("SECRETS_DIR", "/run/secrets"))
    tls = tls_context(secret / "platform-cas.pem", secret / "model.pem", secret / "model.key")
    d = ModelDevice((secret / "serial").read_text(), tls)
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    d.start()
    sent_at = resent_at = 0.0
    n = 0
    while not stopping.wait(0.2):
        now, telemetry = time.monotonic(), d.content("telemetry")
        if EDIT.exists():
            content = json.loads(EDIT.read_text())
            EDIT.unlink()
            print("a technician's edit:", d.edit("telemetry", content), flush=True)
        if now - resent_at > 5:
            resent_at = now
            d.resend()
        if d.answer == "stored" and telemetry.get("enabled") and now - sent_at >= telemetry.get("interval_s", 60):
            sent_at, n = now, n + 1
            d.publish("telemetry", {"seq": n, "temp_mc": 21000 + 500 * (n % 5), "supply_mv": 3300})
    d.stop()


if __name__ == "__main__":
    if sys.argv[1:2] == ["edit"]:
        part = EDIT.with_suffix(".new")
        part.write_text(json.dumps({"enabled": True, "interval_s": int(sys.argv[2])}))
        part.rename(EDIT)
    else:
        main()
