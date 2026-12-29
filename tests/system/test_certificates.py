"""The worker's look at the certificates (demo/certificates.py), on a server of the test's own. In a transaction that is
never committed, so the page doesn't show these alarms."""

import contextlib
import queue
import socket
import ssl
import threading

import psycopg
import pytest
from conftest import MADE, authority
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec
from factory import PEM, certificate

from demo.certificates import Certificates


def made(path, name, days, server=(), ca="platform"):
    key = ec.generate_private_key(ec.SECP256R1())
    cert = certificate(name, key.public_key(), authority(ca), server=server, days=days)
    path.write_bytes(cert.public_bytes(PEM) + key.private_bytes(PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))
    return path


@contextlib.contextmanager
def serving(path, shown=None):
    """`shown` gets each client's certificate."""
    tls = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH, cafile="/run/ca/platform.pem")
    tls.load_cert_chain(path)
    tls.verify_mode = ssl.CERT_NONE if shown is None else ssl.CERT_REQUIRED
    listener = socket.create_server(("127.0.0.1", 0))

    def serve():
        with contextlib.suppress(OSError):      # until it is closed
            while True:
                s, _ = listener.accept()
                with contextlib.suppress(OSError), tls.wrap_socket(s, server_side=True) as t:
                    if shown is not None:
                        shown.put(t.getpeercert(binary_form=True))
                    t.recv(1)
    threading.Thread(target=serve, daemon=True).start()
    try:
        yield listener.getsockname()[1]
    finally:
        listener.close()


@pytest.fixture
def look(tmp_path):
    with psycopg.connect(host="db", dbname="demo", user="postgres", password=MADE["passwords"]["admin"]) as db:
        db.execute("DELETE FROM platform.alarm WHERE kind = 'certificate'")

        def look(broker=30, worker=30, ca="platform"):
            """What the alarm says, with so many days left."""
            own = made(tmp_path / "own", "worker", worker)
            with serving(made(tmp_path / "broker", "emqx", broker, server=["localhost"], ca=ca)) as port:
                assert Certificates(own, "/run/ca/platform.pem", ("localhost", port)).look(db)
            row = db.execute("SELECT detail FROM platform.alarm WHERE serial = '*' AND kind = 'certificate'").fetchone()
            return row and row[0]
        look.db = db
        yield look
        db.rollback()


def test_no_alarm_while_a_renewal_isnt_late(look):
    assert look(broker=10, worker=10) is None


def test_a_late_renewal_is_an_alarm_until_it_is_done(look):
    assert "the broker's certificate expires in 5.0 days" in look(broker=5)
    assert look().startswith("Over, renewed. It was: the broker's")


def test_the_workers_own(look):
    text = look(worker=2)
    assert "the worker's certificate expires in 2.0 days" in text and "broker" not in text


@pytest.mark.parametrize("wrong, says", [({"broker": -0.02}, "has expired: no device can connect"),
                                         ({"ca": "manufacturer"}, "is refused, and the devices refuse it too")])
def test_one_that_no_device_accepts(look, wrong, says):
    assert says in look(**wrong)


def test_a_broker_that_doesnt_answer_isnt_an_alarm(look, tmp_path):
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
    assert not Certificates(made(tmp_path / "own", "worker", 1), "/run/ca/platform.pem", ("localhost", port)).look(look.db)
    assert look.db.execute("SELECT count(*) FROM platform.alarm WHERE kind = 'certificate'").fetchone() == (0,)


def test_the_worker_connects_again_with_its_new_one(tmp_path):
    shown = queue.Queue()
    with serving(made(tmp_path / "broker", "emqx", 30, server=["localhost"]), shown) as port:
        c = Certificates(made(tmp_path / "own", "worker", 1), "/run/ca/platform.pem", ("localhost", port))
        c._served(), c._served()
        made(tmp_path / "own", "worker", 30)
        c.take_the_new()
        c._served()
        first, second, third = (shown.get(timeout=5) for _ in range(3))
        assert first == second != third
        (tmp_path / "own").write_text("rubbish")        # it goes on with the one it has
        c.take_the_new()
        c._served()
        assert shown.get(timeout=5) == third
