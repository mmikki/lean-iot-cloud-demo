"""The site of the demo (docs/site.md), for the tests with its real programs: a device in Python at its broker."""

import contextlib
import queue

import paho.mqtt.client as mqtt
from conftest import CA, signed, until
from factory import GATEWAY, GATEWAY_NAME

HOST = "broker.site.internal"
TAKEN, REFUSED = True, False
# A change of the list, until the cloud knows that the gateway has it. The client sends 20 answers about its configuration at
# once, and after them one each 30 seconds. The tests before may have used them up, and a change before this one may wait too.
LISTED_S = 75


def seen(cloud, serial):
    return cloud.operator("GET", f"/devices/{serial}")[1]


def the_site(cloud):
    return next(s for s in cloud.operator("GET", "/sites")[1] if s["name"] == "site-1")


def gateway_is_released(cloud):
    """Each test's group may be the first to need it."""
    if seen(cloud, GATEWAY)["access"] != "released":
        cloud.change(GATEWAY, "release")
    until(lambda: seen(cloud, GATEWAY)["online"] and the_site(cloud)["uses_our_list"], timeout=60)


class AtSite:
    """What the site's broker answers to a certificate of the manufacturer's."""

    def __init__(self, serial):
        self.serial, self.answers, self.heard = serial, queue.Queue(), queue.Queue()
        self.connections, self.ends = queue.Queue(), queue.Queue()
        c = self.mqtt = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, serial, protocol=mqtt.MQTTv5)
        tls = signed(serial, trusts=CA / "gateways.pem")
        tls.check_hostname = False      # as the board does it: by a name that isn't the address's
        c.tls_set_context(tls)
        c.reconnect_delay_set(1, 1)
        c.on_connect = lambda _c, _u, _f, reason, _p: self.connections.put(reason.value)
        c.on_disconnect = lambda _c, _u, _f, reason, _p: self.ends.put(reason.value)
        c.on_subscribe = lambda _c, _u, mid, reasons, _p: self.answers.put((mid, reasons[0].value))
        c.on_publish = lambda _c, _u, mid, reason, _p: self.answers.put((mid, reason.value))
        c.on_message = lambda _c, _u, m: self.heard.put((m.topic, m.payload))

    def __enter__(self):
        self.mqtt.connect(HOST, 8883)
        self.mqtt.loop_start()
        assert self.connections.get(timeout=10) == 0
        assert ("DNS", GATEWAY_NAME) in self.mqtt.socket().getpeercert()["subjectAltName"]
        return self

    def __exit__(self, *_):
        self.mqtt.disconnect()
        self.mqtt.loop_stop()

    def answer(self, mid):
        while (got := self.answers.get(timeout=5))[0] != mid:
            pass
        return got[1]

    def listens(self, topic):
        """QoS 1 is granted as 1."""
        return self.answer(self.mqtt.subscribe(topic, 1)[1])

    def says(self, topic, body=b"{}"):
        """0, or 16: taken, and nobody listens now, as when the gateway is away. 135: not authorized."""
        return {0: TAKEN, 16: TAKEN, 135: REFUSED}[self.answer(self.mqtt.publish(topic, body, 1).mid)]

    def comes_again(self):
        """Its connection was ended, and it is back."""
        self.ends.get(timeout=15)
        assert self.connections.get(timeout=10) == 0


@contextlib.contextmanager
def one_more_device(cloud, serial, access="limited"):
    """Of the site, by the cloud's database, for as long as this lasts."""
    cloud.db.execute("INSERT INTO platform.device (serial, expected, site, access) VALUES (%s, true, 'site-1', %s) "
                     "ON CONFLICT (serial) DO UPDATE SET site = excluded.site, access = excluded.access", (serial, access))
    try:
        until(lambda: on_the_list(cloud, serial) is True, timeout=LISTED_S)
        yield
    finally:
        cloud.db.execute("UPDATE platform.device SET site = NULL WHERE serial = %s", (serial,))
        until(lambda: on_the_list(cloud, serial) is False, timeout=LISTED_S)


def on_the_list(cloud, serial):
    """Whether the list that the site's broker uses has it. None: it isn't using the one that we last made."""
    d = cloud.domain(GATEWAY, "site")
    has = d and d["status"] == "ok" and d["content"] == d["desired"] and serial in d["content"]["devices"]
    return has if d and has is not None and the_site(cloud)["uses_our_list"] and d == cloud.domain(GATEWAY, "site") else None
