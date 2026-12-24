"""The worker: everything that talks to devices. FOR DEMONSTRATION ONLY: one
process, one thread, one message at a time (docs/production.md, section 3).

    python -m demo.worker
"""

from __future__ import annotations

import json
import logging
import os
import queue
import signal
import ssl
import time
from pathlib import Path

import paho.mqtt.client as mqtt
import psycopg

from .broker import BrokerError, Emqx
from .handlers import Handlers, Send
from .requests import Requests
from .telemetry import PostgresSink

log = logging.getLogger("worker")
SECRETS = Path(os.environ.get("SECRETS_DIR", "/run/secrets"))
PRESENCE = "$SYS/brokers/+/clients/#"
BAN_SYNC_S = int(os.environ.get("BAN_SYNC_S", "60"))
REFUSED = "demo/refused"         # the rule in broker/emqx.conf sends these


class Worker:
    def __init__(self) -> None:
        self.stopping = False
        self.broker_up = False
        self.inbox: queue.Queue[mqtt.MQTTMessage] = queue.Queue(maxsize=10000)
        self.api = Emqx(os.environ.get("EMQX_API", "http://emqx:18083"), secret("api-secret"))
        c = self.mqtt = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, "worker", protocol=mqtt.MQTTv5, manual_ack=True)
        tls = ssl.create_default_context(cafile=str(SECRETS / "platform-ca.pem"))
        tls.load_cert_chain(SECRETS / "worker.pem", SECRETS / "worker.key")
        c.tls_set_context(tls)
        c.on_connect, c.on_disconnect, c.on_message = self._connected, self._disconnected, self._message
        c.reconnect_delay_set(1, 10)

    def _connected(self, client, _userdata, _flags, reason, _properties) -> None:
        if reason.is_failure:
            log.warning("the broker refuses us: %s", reason)
            return
        client.subscribe([("d2c/#", 1), (PRESENCE, 1), (REFUSED, 0)])
        self.broker_up = True
        log.info("connected to the broker")

    def _disconnected(self, _client, _userdata, _flags, reason, _properties) -> None:
        self.broker_up = False
        log.warning("disconnected from the broker: %s", reason)

    def _message(self, _client, _userdata, message) -> None:
        self.inbox.put(message)     # full: the broker waits, and keeps what we haven't acknowledged

    def send(self, sends: list[Send]) -> None:
        for s in sends:
            p = mqtt.Properties(mqtt.PacketTypes.PUBLISH)
            if s.expires_s is not None:
                p.MessageExpiryInterval = s.expires_s
            self.mqtt.publish(s.topic, s.payload, s.qos, properties=p)

    def handle(self, handlers: Handlers, message: mqtt.MQTTMessage) -> None:
        if message.topic.startswith("$SYS/"):
            client, event = message.topic.split("/")[-2:]
            body = json.loads(message.payload)
            serial = client.removeprefix("d:")      # the devices' prefix: broker/emqx.conf
            if client != serial and body.get("username") == serial:
                handlers.presence(serial, event == "connected", str(body.get("reason", "")))
        elif message.topic == REFUSED:
            body = json.loads(message.payload)
            handlers.refused(str(body.get("username")), str(body.get("topic")))
        else:
            self.send(handlers.message(message.topic, message.payload))
        # After the commit: at QoS 1 the broker sends again what we lost.
        self.mqtt.ack(message.mid, message.qos)

    def run(self) -> None:
        with psycopg.connect(host=os.environ.get("DB_HOST", "db"), dbname="demo", user="demo_worker",
                             password=secret("db-password"), autocommit=True) as db:
            handlers = Handlers(db, PostgresSink(db))
            requests = Requests(db, handlers, self.api)
            # Whoever was connected when we stopped may have left since.
            db.execute("UPDATE platform.device SET online = false WHERE online")
            p = mqtt.Properties(mqtt.PacketTypes.CONNECT)
            p.SessionExpiryInterval = 3600      # what comes while we restart waits at the broker
            self.mqtt.connect_async(os.environ.get("BROKER_HOST", "emqx"), 8884, clean_start=False, properties=p)
            self.mqtt.loop_start()
            due = dict.fromkeys(("requests", "beat", "resend", "tidy", "bans", "silent"), 0.0)

            def every(what: str, seconds: float) -> bool:
                if time.monotonic() < due[what]:
                    return False
                due[what] = time.monotonic() + seconds
                return True

            while not self.stopping:
                try:
                    self.handle(handlers, self.inbox.get(timeout=0.1))
                except queue.Empty:
                    pass
                if every("requests", 0.2) and self.broker_up:
                    while (sends := requests.next()) is not None:
                        self.send(sends)
                    self.send(handlers.commands())
                if every("beat", 2):
                    db.execute("INSERT INTO platform.worker (beat_at, broker) VALUES (now(), %s) ON CONFLICT (one) "
                               "DO UPDATE SET beat_at = now(), broker = excluded.broker", (self.broker_up,))
                if self.broker_up and every("resend", 10):
                    self.send(handlers.resend_config())
                if self.broker_up and every("bans", BAN_SYNC_S):
                    try:
                        requests.agree_on_who_is_shut_out()
                        self.see_who_is_here(db)
                    except BrokerError as e:
                        log.warning("%s", e)
                        due["bans"] = time.monotonic() + 5
                if every("silent", 15):
                    handlers.silent()
                if every("tidy", 600):
                    tidy(db)
            self.mqtt.disconnect()
            self.mqtt.loop_stop()

    def see_who_is_here(self, db: psycopg.Connection) -> None:
        here = self.api.connected()
        db.execute("UPDATE platform.device SET online = (serial = ANY(%s)) WHERE online <> (serial = ANY(%s))",
                   (list(here), list(here)))


def tidy(db: psycopg.Connection) -> None:
    """docs/data-model.md, section 7."""
    days = int(os.environ.get("TELEMETRY_DAYS", "7"))
    db.execute("DELETE FROM telemetry.reading WHERE received_at < now() - make_interval(days => %s)", (days,))
    db.execute("DELETE FROM platform.command WHERE state IN ('answered', 'expired') AND created_at < now() - interval '30 days'")
    db.execute("DELETE FROM platform.alarm WHERE closed_at < now() - interval '30 days'")
    db.execute("DELETE FROM platform.presence WHERE at < now() - interval '1 day'")


def secret(name: str) -> str:
    return (SECRETS / name).read_text().strip()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    log.warning("FOR DEMONSTRATION ONLY: not for production (docs/production.md)")
    worker = Worker()

    def stop(*_) -> None:
        worker.stopping = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    worker.run()


if __name__ == "__main__":
    main()
