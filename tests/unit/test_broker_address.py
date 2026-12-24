"""A name lookup that nobody answers doesn't hold a call to the broker's API."""

import socket
import threading
import time

import pytest
from demo import broker

ANSWER = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.7", 0))]


@pytest.fixture
def silence(monkeypatch):
    """From now on no lookup is answered, until the test ends."""
    end = threading.Event()
    asked = []

    def lookup(*_):
        asked.append(1)
        end.wait(30)
        raise socket.gaierror("no answer")
    monkeypatch.setattr(broker, "LOOKUP_S", 0.1)
    yield lambda: (monkeypatch.setattr(socket, "getaddrinfo", lookup), asked)[1]
    end.set()


def test_the_last_known_address_is_used(monkeypatch, silence):
    a = broker.Address("emqx")
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_: ANSWER)
    assert a.now() == "192.0.2.7"
    asked = silence()
    began = time.monotonic()
    assert [a.now() for _ in range(5)] == ["192.0.2.7"] * 5
    assert time.monotonic() - began < 2
    assert len(asked) == 1      # not one more thread for each call


def test_an_address_never_known_is_an_error_soon(silence):
    silence()
    began = time.monotonic()
    with pytest.raises(broker.BrokerError):
        broker.Emqx("http://emqx:18083", "x").shut_out_now()
    assert time.monotonic() - began < 2


def test_a_new_address_replaces_the_old(monkeypatch):
    a = broker.Address("emqx")
    a.known = "192.0.2.1"
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_: ANSWER)
    assert a.now() == "192.0.2.7"
