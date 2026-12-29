"""Who may do what, and attacks on it (ACC, OPS-4, EVD-3)."""

import ssl
import time

from conftest import signed, until
from model_device import ModelDevice

NOT_AUTHORIZED, BANNED = 0x87, 0x8A


def refused(d):
    """TLS turns it away: in TLS 1.3 the client may think it has a connection
    until the server's alert comes, but MQTT never answers."""
    try:
        d.start()
        time.sleep(2)
        assert d.connections.empty(), "it was let in"
        assert not d.ends.empty()       # and the connection was closed
    except (ssl.SSLError, ConnectionError):
        pass
    finally:
        d.stop()


def test_an_unknown_device_is_an_alarm_and_limited(cloud, device):
    d = device("T-NEW-1", expected=False)
    assert d.answer == "hold" and "unknown_device" in cloud.alarms(d.serial)
    got = cloud.operator("GET", f"/devices/{d.serial}")[1]
    assert (got["expected"], got["access"]) == (False, "limited")


def test_a_device_cant_skip_its_release(cloud, device):
    d = device("T-SKIP-1")
    d.publish("telemetry", {"temp_mc": 1})
    until(lambda: "refused_publish" in cloud.alarms(d.serial))
    assert cloud.one("SELECT count(*) FROM telemetry.reading WHERE serial = %s", d.serial) == 0


def test_a_held_device_may_say_how_it_is(cloud, device):
    """The health report's topic, and no more: only the telemetry after it is refused."""
    d = device("T-HEALTH-1")
    assert d.answer == "hold"
    d.publish("health", {"v": 1})
    d.publish("telemetry", {"temp_mc": 1})
    alarm = until(lambda: cloud.alarms(d.serial).get("refused_publish"))
    assert alarm["count"] == 1 and "telemetry" in alarm["detail"]


def test_a_device_cant_speak_for_another(cloud, device):
    liar, victim = device("T-LIAR-1"), device("T-VICTIM-1")
    for x in (liar, victim):
        cloud.released(x.serial)
    liar.mqtt.publish(f"d2c/{victim.serial}/telemetry", b'{"temp_mc": 1}', 1)
    until(lambda: victim.serial in cloud.alarms(liar.serial).get("refused_publish", {"detail": ""})["detail"])
    assert cloud.one("SELECT count(*) FROM telemetry.reading WHERE serial = %s", victim.serial) == 0


def test_a_device_named_as_the_back_end_isnt_the_back_end(cloud, device):
    """ACC-5: neither with the name on the devices' listener, nor on the back end's."""
    d = device("worker", expected=False)
    before = cloud.one("SELECT beat_at FROM platform.worker")
    codes = []
    d.mqtt.on_subscribe = lambda _c, _u, _m, rcs, _p: codes.append([r.value for r in rcs])
    d.mqtt.subscribe([("d2c/#", 1), ("$SYS/#", 0), ("demo/refused", 0)])
    assert until(lambda: codes) == [[NOT_AUTHORIZED] * 3]
    # Nor does it push the back end off the broker, as one client ID would. It is held for trying (demo/watch.py).
    time.sleep(3)
    assert cloud.one("SELECT broker AND beat_at > %s FROM platform.worker", before)
    assert "refused_subscribe" in cloud.alarms("worker") and d.ends.qsize() == 1
    refused(ModelDevice("worker", signed("worker"), port=8884))


def test_the_platforms_ca_makes_no_devices(cloud):
    refused(ModelDevice("T-CA-1", signed("T-CA-1", ca="platform")))


def test_hold_ends_the_session_and_narrows_it(cloud, device):
    """ACC-7"""
    d = device("T-HOLD-1")
    cloud.released(d.serial)
    until(lambda: d.answer == "stored")
    assert cloud.change(d.serial, "hold") == ("done", None)
    d.ends.get(timeout=5)
    until(lambda: d.answer == "hold")


def test_shut_out_and_let_in_again(cloud, device):
    """ACC-7, ACC-8: with a reason code, and undone without a new certificate."""
    tls = signed("T-BLOCK-1")
    d = device("T-BLOCK-1", tls=tls)
    assert cloud.change(d.serial, "block") == ("done", None)
    d.ends.get(timeout=5)
    d.connections.get()
    assert d.connections.get(timeout=10) == BANNED
    assert cloud.change(d.serial, "release")[0] == "failed"
    assert cloud.change(d.serial, "hold")[0] == "failed"
    d.stop()
    assert cloud.change(d.serial, "unblock") == ("done", None)
    assert device("T-BLOCK-1", tls=tls).answer == "hold"


def test_two_devices_with_one_identity_are_an_alarm(cloud, device):
    tls = signed("T-CLONE-1")
    device("T-CLONE-1", tls=tls), device("T-CLONE-1", tls=tls)       # each comes back and pushes the other off
    until(lambda: "clone" in cloud.alarms("T-CLONE-1"), timeout=20)


def test_one_that_keeps_reconnecting_is_an_alarm(cloud, device):
    tls = signed("T-FLAP-1")
    for _ in range(12):
        d = device("T-FLAP-1", tls=tls, start=False)
        d.start()
        d.connections.get(timeout=5)
        d.stop()
    until(lambda: "flapping" in cloud.alarms("T-FLAP-1"))
    assert "clone" not in cloud.alarms("T-FLAP-1")


def test_one_that_never_reports_is_an_alarm(cloud, device):
    d = device("T-MUTE-1", start=False)
    d.core._state = lambda *a, **k: None
    d.start()
    until(lambda: "no_report" in cloud.alarms(d.serial), timeout=40)


def test_the_broker_agrees_with_the_database_about_who_is_shut_out(cloud, device):
    """The ban list is a copy: it is put right by itself."""
    cloud.db.execute("INSERT INTO platform.device (serial, expected, access) VALUES ('T-SYNC-1', true, 'blocked')")
    d = device("T-SYNC-1", start=False)
    d.start()
    time.sleep(0.5)
    assert d.answer is None         # even before the copy is right, no rule lets it do anything
    until(lambda: BANNED in list(d.connections.queue), timeout=30, every=0.5)
