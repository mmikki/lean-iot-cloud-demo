"""A name lookup that nobody answers doesn't hold whoever needs the address."""

import socket
import threading
import time

import psycopg
import pytest
from demo import address, broker

ANSWER = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.7", 0))]


@pytest.fixture
def silence(monkeypatch):
    """From now on no lookup is answered, until the test ends."""
    end = threading.Event()
    asked = []

    def lookup(*_):
        asked.append(1)
        end.wait(30)
        raise socket.gaierror(socket.EAI_AGAIN, "no answer")
    monkeypatch.setattr(address, "LOOKUP_S", 0.3)
    yield lambda: (monkeypatch.setattr(socket, "getaddrinfo", lookup), asked)[1]
    end.set()


def test_the_last_known_address_is_used(monkeypatch, silence):
    a = address.Address("emqx")
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_: ANSWER)
    assert a.now() == "192.0.2.7"
    asked = silence()
    began = time.monotonic()
    assert [a.now() for _ in range(20)] == ["192.0.2.7"] * 20
    assert time.monotonic() - began < 2     # one wait for them all, not 20
    assert len(asked) == 1                  # nor one more thread for each


def test_an_address_never_known_is_an_error_soon(monkeypatch, silence):
    silence()
    began = time.monotonic()
    with pytest.raises(broker.BrokerError):
        broker.Emqx("http://emqx:18083", "x").shut_out_now()
    monkeypatch.setattr(address, "DATABASE", address.Address("db"))
    with pytest.raises(psycopg.OperationalError):
        address.connect_to_database("demo_web", "x")
    assert time.monotonic() - began < 2


def test_a_new_address_replaces_the_old(monkeypatch):
    a = address.Address("emqx")
    a.known = "192.0.2.1"
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_: ANSWER)
    assert a.now() == "192.0.2.7"


def test_an_address_where_nobody_answers_is_forgotten(monkeypatch):
    """A failed lookup alone forgets nothing. A failed connection does: a
    stopped database is then an error at once, not a wait each time."""
    def fails(*_):
        raise socket.gaierror(socket.EAI_AGAIN, "no such name")
    monkeypatch.setattr(socket, "getaddrinfo", fails)
    tried = []

    def connect(**kw):
        tried.append(kw["hostaddr"])
        raise psycopg.errors.ConnectionTimeout("nobody there")
    monkeypatch.setattr(address.psycopg, "connect", connect)
    a = address.Address("db")
    a.known = "192.0.2.1"
    monkeypatch.setattr(address, "DATABASE", a)
    assert a.now() == "192.0.2.1"
    for _ in range(3):
        with pytest.raises(psycopg.OperationalError):
            address.connect_to_database("demo_web", "x")
    assert tried == ["192.0.2.1"]


def test_so_is_the_brokers(monkeypatch):
    def fails(*_):
        raise socket.gaierror(socket.EAI_AGAIN, "no such name")
    monkeypatch.setattr(socket, "getaddrinfo", fails)
    e = broker.Emqx("http://emqx:1", "x")
    e.address.known = "127.0.0.1"       # nobody listens on port 1
    with pytest.raises(broker.BrokerError):
        e.shut_out_now()
    assert e.address.known is None
