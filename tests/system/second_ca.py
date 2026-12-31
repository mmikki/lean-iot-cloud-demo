"""The platform CA's key is stolen, and the cloud goes over to its second CA: test.sh runs ./demo.sh switch-ca between these.

The devices trust both, so the thief can still pose as the cloud to them. That ends when an update takes the first CA out of
them, which the demo can't show yet (docs/production.md)."""

import json
import socket
import ssl
from pathlib import Path

import pytest
from conftest import CA, SECOND_CA, authority, signed, until
from cryptography import x509

KEPT = Path("/state/second_ca.json")
# All that connect to the cloud's own broker, of every kind, and two that come through the site's gateway.
REAL = ["DEMO-0001", "DEMO-0002", "DEMO-0003", "FW-0001", "FW-0002", "FW-0003", "MODEL-0001", "GW-0001"]
FIRST, SECOND = CA / "platform.pem", SECOND_CA / "platform.pem"
CONNECT = bytes.fromhex("100c00044d5154540402003c0000")     # MQTT 3.1.1, a clean session


def served(trusts):
    """The broker's certificate, as a device gets it that trusts one CA only: accepted, or this fails."""
    tls = signed("T-SECOND-1", trusts=trusts)
    with socket.create_connection(("emqx", 8883), timeout=5) as s, tls.wrap_socket(s, server_hostname="emqx") as t:
        return x509.load_der_x509_certificate(t.getpeercert(binary_form=True))


def back_end_takes(where, trusts):
    """Does the back end's listener take a client that this platform CA signed? With a name of its own, or it would push the
    worker off."""
    tls = signed("thief", "platform", trusts, where)
    with socket.create_connection(("emqx", 8884), timeout=5) as s:
        try:
            with tls.wrap_socket(s, server_hostname="emqx") as t:
                t.sendall(CONNECT)
                return t.recv(4) == bytes.fromhex("20020000")
        except ssl.SSLCertVerificationError:
            raise                               # it is the broker that isn't who we think
        except (ssl.SSLError, ConnectionError):
            return False                        # with TLS 1.3, the refusal comes after the handshake


@pytest.mark.before
def test_before_the_switch(cloud):
    here = "SELECT count(*) FROM platform.device WHERE online AND serial = ANY(%s)"
    until(lambda: cloud.one(here, REAL) == len(REAL), timeout=90)
    served(FIRST).verify_directly_issued_by(authority("platform")[1])
    assert back_end_takes(CA, FIRST), "whoever has the first CA's key gets in: that is what the switch is for"
    assert not back_end_takes(SECOND_CA, FIRST)
    KEPT.write_text(json.dumps(str(cloud.one("SELECT now()"))))


@pytest.mark.after
def test_every_kind_of_device_comes_back(cloud):
    at = json.loads(KEPT.read_text())
    served(SECOND).verify_directly_issued_by(authority("platform", SECOND_CA)[1])

    def missing():
        new = {r[0] for r in cloud.db.execute(
            "SELECT d.serial::text FROM platform.device d JOIN platform.registration r ON r.id = d.registration "
            "WHERE d.online AND r.received_at > %s AND d.serial = ANY(%s)", (at, REAL))}
        return set(REAL) - new
    try:
        until(lambda: not missing(), timeout=150)
    except AssertionError:
        raise AssertionError(f"not back: {missing()}") from None


@pytest.mark.after
def test_the_stolen_cas_certificates_are_worth_nothing_to_the_back_end(cloud):
    assert not back_end_takes(CA, SECOND), "the thief can still be the worker"
    assert back_end_takes(SECOND_CA, SECOND)
    with pytest.raises(ssl.SSLCertVerificationError):
        served(FIRST)


@pytest.mark.after
def test_the_worker_works_and_has_nothing_to_complain_of(cloud):
    was = cloud.one("SELECT access::text FROM platform.device WHERE serial = 'MODEL-0001'")
    assert cloud.change("MODEL-0001", "hold") == ("done", None)
    if was == "released":
        cloud.released("MODEL-0001")

    def quiet():
        detail = cloud.alarms("*").get("certificate", {"detail": ""})["detail"]
        return not detail or detail.startswith("Over")
    until(quiet, timeout=20)
