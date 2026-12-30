"""The model device's subscription, without a broker."""

import importlib
import queue
import ssl
import sys
from pathlib import Path

import pytest
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.reasoncodes import ReasonCode

sys.path.append(str(Path(__file__).resolve().parents[2] / "device"))
model_device = importlib.import_module("model_device")
GRANTED, REFUSED = (ReasonCode(PacketTypes.SUBACK, name) for name in ("Granted QoS 1", "Not authorized"))


@pytest.fixture
def d(monkeypatch):
    monkeypatch.setattr(model_device, "AGAIN_S", 0.05)
    d = model_device.ModelDevice("T-1", ssl.create_default_context())
    d.asked, d.began, d.online = queue.Queue(), [], True
    monkeypatch.setattr(d.mqtt, "is_connected", lambda: d.online)
    monkeypatch.setattr(d.mqtt, "subscribe", lambda *what: d.asked.put(what))
    monkeypatch.setattr(d, "_begin", lambda: d.began.append(True))
    d.is_told = lambda reason: d.mqtt.on_subscribe(d.mqtt, None, 1, [reason], None)
    d.connects = lambda: d.mqtt.on_connect(d.mqtt, None, None, ReasonCode(PacketTypes.CONNACK, "Success"), None)
    d.connects()
    assert d.asked.get(timeout=1) == ("c2d/T-1/#", 1)
    return d


def test_a_refused_subscription_is_asked_for_again_until_it_is_granted(d):
    for _ in range(3):
        d.is_told(REFUSED)
        assert d.asked.get(timeout=1) == ("c2d/T-1/#", 1)
    assert not d.began              # it hears nothing yet, so it doesn't register
    d.is_told(GRANTED)
    assert d.began == [True]
    with pytest.raises(queue.Empty):
        d.asked.get(timeout=0.2)


def test_what_was_refused_on_the_connection_before_isnt_asked_for_twice(d):
    d.is_told(REFUSED)
    d.connects()
    assert d.asked.get(timeout=1)   # the new connection's own
    with pytest.raises(queue.Empty):
        d.asked.get(timeout=0.2)


def test_it_doesnt_ask_without_a_connection(d):
    d.is_told(REFUSED)
    d.online = False
    with pytest.raises(queue.Empty):
        d.asked.get(timeout=0.2)
