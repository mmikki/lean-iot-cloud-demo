"""The broker's certificate is renewed while the devices are connected: test.sh runs the renewer between these."""

import datetime as dt
import json
import socket
import time
from pathlib import Path

import pytest
from conftest import SECOND_CA, signed, until
from cryptography import x509

KEPT, HOLDING = Path("/state/renewal.json"), Path("/state/holding")
REAL = ["DEMO-0001", "DEMO-0002", "DEMO-0003", "FW-0001", "FW-0002", "MODEL-0001"]


def served(tls):
    """The certificate that a device gets from the broker: accepted, or this fails."""
    with socket.create_connection(("emqx", 8883), timeout=5) as s, tls.wrap_socket(s, server_hostname="emqx") as t:
        return x509.load_der_x509_certificate(t.getpeercert(binary_form=True))


def days(cert):
    return (cert.not_valid_after_utc - dt.datetime.now(dt.UTC)).total_seconds() / 86400


def alarm(cloud):
    return cloud.alarms("*").get("certificate", {"detail": ""})["detail"]


def all_here(cloud):
    return cloud.one("SELECT count(*) FROM platform.device WHERE online AND serial = ANY(%s)", REAL) == len(REAL)


def connections(cloud):
    return cloud.db.execute("SELECT serial::text, count(*) FROM platform.presence WHERE event = 'connected' "
                            "AND serial = ANY(%s) GROUP BY serial ORDER BY serial", (REAL,)).fetchall()


@pytest.mark.by_itself
def test_the_broker_takes_it_and_keeps_the_connections(cloud, device):
    tls = signed("T-RENEW-1")
    d = device("T-RENEW-1", tls=tls)
    old = served(tls)
    assert 29 < days(old) < 30
    HOLDING.touch()
    end = time.monotonic() + 150
    while (new := served(tls)) == old:          # each handshake in between must work too
        assert time.monotonic() < end, "the broker still serves the old one"
        time.sleep(0.5)
    assert new.public_key() != old.public_key()
    assert d.ends.empty() and d.mqtt.is_connected()
    assert cloud.change(d.serial, "hold") == ("done", None)     # which ends its connection
    d.ends.get(timeout=5)
    until(lambda: d.answer == "hold")


@pytest.mark.before
def test_before(cloud):
    until(lambda: all_here(cloud), timeout=40)
    assert alarm(cloud) == ""
    KEPT.write_text(json.dumps(connections(cloud)))


@pytest.mark.late
def test_a_late_renewal_is_an_alarm(cloud):
    until(lambda: "the broker's certificate expires in 5.0 days" in alarm(cloud))


@pytest.mark.after
def test_the_real_devices_stayed_and_accept_the_new_one(cloud):
    until(lambda: alarm(cloud).startswith("Over, renewed"))
    before = connections(cloud)
    assert [list(c) for c in before] == json.loads(KEPT.read_text()), "one had to connect again"
    now = cloud.one("SELECT now()")
    for serial in ("DEMO-0003", "FW-0001", "MODEL-0001"):
        was = cloud.one("SELECT access::text FROM platform.device WHERE serial = %s", serial)
        assert cloud.change(serial, "hold") == ("done", None)
        until(lambda s=serial: cloud.one("SELECT count(*) FROM platform.presence WHERE event = 'connected' AND serial = %s "
                                         "AND at > %s", s, now), timeout=30)
        until(lambda s=serial: cloud.one("SELECT r.received_at > %s FROM platform.device d JOIN platform.registration r "
                                         "ON r.id = d.registration WHERE d.serial = %s", now, s), timeout=30)
        if was == "released":
            cloud.released(serial)


@pytest.mark.older
def test_an_older_installation_goes_on(cloud):
    until(lambda: all_here(cloud), timeout=60)
    # It was switched to its second CA before, and the start of an update hasn't brought the first one back.
    assert 29 < days(served(signed("T-RENEW-1", trusts=SECOND_CA / "platform.pem"))) < 30
