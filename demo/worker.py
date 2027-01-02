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
import threading
import time
from pathlib import Path

import paho.mqtt.client as mqtt
import psycopg

from .batches import Batches
from .broker import BrokerError, Emqx
from .certificates import Certificates
from .changes import JUST_BACK_S
from .fleet import Fleet
from .handlers import Handlers, Send, database_away
from .requests import Requests
from .telemetry import PostgresSink

log = logging.getLogger("worker")
SECRETS = Path(os.environ.get("SECRETS_DIR", "/run/secrets"))
OWN = Path("/run/tls/worker.pem")       # with its key; the renewer's
BROKER = os.environ.get("BROKER_HOST", "emqx"), 8884
PRESENCE = "$SYS/brokers/+/clients/#"
BAN_SYNC_S = int(os.environ.get("BAN_SYNC_S", "60"))
LOOK_S = int(os.environ.get("LOOK_S", "15"))      # for who is silent
CERT_LOOK_S = int(os.environ.get("CERT_LOOK_S", "3600"))
REFUSED = "demo/refused"         # the rule in broker/emqx.conf sends these


class Worker:
    """One connection to the database, and one to the broker, for as long as
    both hold. When the database goes away, run() raises, and main() starts
    anew. The broker keeps our session meanwhile, with every message we
    haven't acknowledged."""

    def __init__(self, stopping: threading.Event, certificates: Certificates) -> None:
        self.stopping = stopping
        self.connected = False
        self.broker_up = False      # connected, and our subscriptions accepted
        self.know_who_is_here = False
        self.back_at = 0.0          # since when broker_up
        self.routed = lambda sends: sends       # by which way each goes: run() knows, with the database
        self.inbox: queue.Queue[mqtt.MQTTMessage] = queue.Queue(maxsize=10000)
        self.api = Emqx(os.environ.get("EMQX_API", "http://emqx:18083"), secret("api-secret"))
        c = self.mqtt = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, "worker", protocol=mqtt.MQTTv5, manual_ack=True)
        self.certificates = certificates
        c.tls_set_context(certificates.tls)
        c.on_connect, c.on_disconnect, c.on_message = self._connected, self._disconnected, self._message
        c.on_connect_fail = lambda _client, _userdata: certificates.take_the_new()
        c.on_subscribe = self._subscribed
        c.reconnect_delay_set(1, 10)

    def _connected(self, _client, _userdata, _flags, reason, _properties) -> None:
        if reason.is_failure:
            log.warning("the broker refuses us: %s", reason)
            return
        self.connected = True       # the main loop subscribes, until it is accepted

    def _subscribed(self, _client, _userdata, _mid, reasons, _properties) -> None:
        """The broker refuses everything while it can't read its rules from
        the database, which may be longer than the database is away."""
        if any(r.is_failure for r in reasons):
            log.warning("the broker refuses our subscriptions: %s", ", ".join(map(str, reasons)))
        elif not self.broker_up:
            self.broker_up, self.back_at = True, time.monotonic()
            log.info("connected to the broker")

    def _disconnected(self, _client, _userdata, _flags, reason, _properties) -> None:
        self.connected = self.broker_up = self.know_who_is_here = False
        log.warning("disconnected from the broker: %s", reason)
        self.certificates.take_the_new()

    def _message(self, _client, _userdata, message) -> None:
        self.inbox.put(message)     # full: the broker waits, and keeps what we haven't acknowledged

    def send(self, sends: list[Send]) -> None:
        for s in self.routed(sends):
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
            serial = str(body.get("username"))
            if body.get("clientid") == f"d:{serial}":       # not one of the back end's, as when the database is away
                handlers.refused(serial, str(body.get("action")), str(body.get("topic")))
        else:
            self.send(handlers.message(message.topic, message.payload))
        # After the commit: at QoS 1 the broker sends again what we lost.
        self.mqtt.ack(message.mid, message.qos)

    def run(self) -> None:
        with psycopg.connect(host=os.environ.get("DB_HOST", "db"), dbname="demo", user="demo_worker",
                             password=secret("db-password"), autocommit=True, connect_timeout=3) as db:
            handlers = Handlers(db, PostgresSink(db))
            self.routed = handlers.sites.routed
            requests = Requests(db, handlers, self.api)
            batches, fleet = Batches(db, requests), Fleet(db, handlers)
            # Whoever was connected when we stopped may have left since.
            db.execute("UPDATE platform.device SET online = false WHERE online")
            p = mqtt.Properties(mqtt.PacketTypes.CONNECT)
            p.SessionExpiryInterval = 3600      # what comes while we restart waits at the broker
            self.mqtt.connect_async(*BROKER, clean_start=False, properties=p)
            self.mqtt.loop_start()
            try:
                self.work(db, handlers, requests, batches, fleet)
            finally:
                self.mqtt.disconnect()
                self.mqtt.loop_stop()

    def work(self, db: psycopg.Connection, handlers: Handlers, requests: Requests, batches: Batches,
             fleet: Fleet) -> None:
        due = dict.fromkeys(("subscribe", "requests", "maintenance", "beat", "resend", "tidy", "bans", "silent",
                             "certificates", "suspects", "sites"), 0.0)

        def every(what: str, seconds: float) -> bool:
            if time.monotonic() < due[what]:
                return False
            due[what] = time.monotonic() + seconds
            return True

        while not self.stopping.is_set():
            try:
                self.handle(handlers, self.inbox.get(timeout=0.1))
            except queue.Empty:
                pass
            if self.connected and not self.broker_up and every("subscribe", 2):
                self.mqtt.subscribe([("d2c/#", 1), (PRESENCE, 1), (REFUSED, 0)])
            if handlers.watch.to_end and every("suspects", 0) and not requests.end_the_suspects():
                due["suspects"] = time.monotonic() + 5
            if every("requests", 0.2) and self.broker_up:
                self.send(fleet.step())         # before all else: nothing goes out that it stops
                while (sends := requests.next()) is not None:
                    self.send(sends)
                self.send(batches.step())       # after the requests: those are older, or for one device
                if every("sites", 0.5):         # before the commands: they go to whom it says is connected
                    self.send(handlers.sites.step())
                self.send(handlers.commands())
                if every("maintenance", 0.5):
                    self.send(handlers.maintenance())
            if every("beat", 2):
                beat(db, self.broker_up)
            if self.broker_up and every("resend", 10):
                self.send(handlers.resend_config())
            if self.broker_up and every("bans", BAN_SYNC_S):
                try:
                    requests.agree_on_who_is_shut_out()
                    self.see_who_is_here(db)
                    self.know_who_is_here = True
                except BrokerError as e:
                    log.warning("%s", e)
                    due["bans"] = time.monotonic() + 5
            if every("silent", LOOK_S):
                handlers.silent()
                if self.know_who_is_here:       # or those who came while we were away would be quiet
                    handlers.quiet.look()
                    if time.monotonic() - self.back_at > JUST_BACK_S:
                        handlers.changes.look()
            handlers.traffic.look()
            if every("certificates", CERT_LOOK_S) and not self.certificates.look(db):
                due["certificates"] = time.monotonic() + min(60, CERT_LOOK_S)
            if every("tidy", 600):
                tidy(db)

    def see_who_is_here(self, db: psycopg.Connection) -> None:
        here = self.api.connected()
        db.execute("UPDATE platform.device d SET online = (serial = ANY(%s)) WHERE online <> (serial = ANY(%s)) AND NOT EXISTS "
                   "(SELECT 1 FROM platform.registration r WHERE r.id = d.registration AND r.via IS NOT NULL)",
                   (list(here), list(here)))


def beat(db: psycopg.Connection, broker: bool) -> None:
    """Our sign of life. After more than an hour without the broker, `since` starts again: the devices couldn't be heard."""
    db.execute("INSERT INTO platform.worker AS w (beat_at, broker, broker_at, since) "
               "VALUES (now(), %(up)s, CASE WHEN %(up)s THEN now() END, now()) "
               "ON CONFLICT (one) DO UPDATE SET beat_at = now(), broker = excluded.broker, "
               "since = CASE WHEN excluded.broker AND (w.broker_at > now() - interval '1 hour') IS NOT TRUE THEN now() "
               "ELSE w.since END, broker_at = coalesce(excluded.broker_at, w.broker_at)", {"up": broker})


def tidy(db: psycopg.Connection) -> None:
    """docs/data-model.md, section 7."""
    days = int(os.environ.get("TELEMETRY_DAYS", "7"))
    db.execute("DELETE FROM telemetry.reading WHERE received_at < now() - make_interval(days => %s)", (days,))
    db.execute("DELETE FROM telemetry.site_reading WHERE received_at < now() - make_interval(days => %s)", (days,))
    db.execute("DELETE FROM platform.command WHERE state IN ('answered', 'expired') AND created_at < now() - interval '30 days'")
    db.execute("DELETE FROM platform.rollout WHERE finished_at < now() - interval '1 year'")      # with its orders
    db.execute("DELETE FROM platform.batch WHERE finished_at < now() - interval '1 year'")
    db.execute("DELETE FROM platform.maintenance_order WHERE rollout IS NULL AND finished_at < now() - interval '1 year'")
    db.execute("DELETE FROM platform.alarm WHERE closed_at < now() - interval '30 days'")
    db.execute("DELETE FROM platform.presence WHERE at < now() - interval '1 day'")
    db.execute("DELETE FROM platform.restart WHERE at < now() - interval '1 day'")


def secret(name: str) -> str:
    return (SECRETS / name).read_text().strip()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    log.warning("FOR DEMONSTRATION ONLY: not for production (docs/production.md)")
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    # Not left to the container's restart: Podman starts nothing whose
    # dependency, here the database, is stopped.
    while not stopping.is_set():
        try:
            Worker(stopping, Certificates(OWN, OWN.with_name("ca.pem"), BROKER)).run()
        except psycopg.Error as e:
            if not database_away(e):
                raise
            log.warning("the database is away: %s", str(e).strip())
            stopping.wait(2)


if __name__ == "__main__":
    main()
