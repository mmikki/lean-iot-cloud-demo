"""A bare MQTT 5 client for the experiments: what the broker lets it do."""
import queue
import ssl
import time

import paho.mqtt.client as mqtt

PKI = "/run/pki"


class Client:
    def __init__(self, cert, port=8883, ca="platform-ca", clean=True, client_id="whatever-it-likes"):
        self.messages, self.events = queue.Queue(), queue.Queue()
        c = self.c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id, protocol=mqtt.MQTTv5)
        ctx = ssl.create_default_context(cafile=f"{PKI}/{ca}.pem")
        ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
        ctx.load_cert_chain(f"{PKI}/{cert}.pem", f"{PKI}/{cert}.key")
        c.tls_set_context(ctx)
        c.on_message = lambda _c, _u, m: self.messages.put((m.topic, m.payload))
        c.on_connect = lambda _c, _u, _f, rc, _p: self.events.put(("connect", rc.value))
        c.on_disconnect = lambda _c, _u, _f, rc, _p: self.events.put(("disconnect", rc.value))
        c.on_subscribe = lambda _c, _u, mid, rcs, _p: self.events.put(("sub", [r.value for r in rcs]))
        c.on_publish = lambda _c, _u, mid, rc, _p: self.events.put(("pub", rc.value))
        c.reconnect_delay_set(60, 60)
        p = mqtt.Properties(mqtt.PacketTypes.CONNECT)
        p.SessionExpiryInterval = 0 if clean else 3600
        c.connect("emqx", port, clean_start=clean, properties=p)
        c.loop_start()
        self.connected = self.event("connect")

    def event(self, kind, timeout=5):
        end = time.monotonic() + timeout
        while (left := end - time.monotonic()) > 0:
            try:
                k, v = self.events.get(timeout=left)
            except queue.Empty:
                break
            if k == kind:
                return v
        return None

    def sub(self, topic):
        self.c.subscribe(topic, 1)
        r = self.event("sub")
        return r and r[0] < 0x80

    def pub(self, topic, payload=b"x"):
        """QoS 1: the broker says whether it took it (0x87: not authorized)."""
        self.c.publish(topic, payload, 1)
        r = self.event("pub")
        return r is not None and r < 0x80

    def got(self, timeout=1.0):
        try:
            return self.messages.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self):
        self.c.disconnect()
        self.c.loop_stop()
