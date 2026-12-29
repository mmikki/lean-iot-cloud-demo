"""device/renewer.py: a new key each time, in one file with its certificate, and the old one stays when anything fails."""

import os
import sys
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization as ser

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "device"))
import renewer  # noqa: E402
from factory import new_ca, write_pair  # noqa: E402


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(renewer, "ROOT", tmp_path)
    monkeypatch.setattr(renewer, "FOR", {who: (name, server, os.getgid()) for who, (name, server, _) in renewer.FOR.items()})
    write_pair(tmp_path / "ca", "platform", *new_ca("A CA"))
    for who in renewer.FOR:
        (tmp_path / who).mkdir()
    return tmp_path


def read(root, who):
    text = (root / who / f"{who}.pem").read_bytes()
    assert (root / who / f"{who}.pem").stat().st_mode & 0o777 == 0o440
    cert, key = x509.load_pem_x509_certificate(text), ser.load_pem_private_key(text, None)
    assert cert.public_key() == key.public_key()
    assert [f.name for f in (root / who).iterdir()] == [f"{who}.pem"], "nothing is left behind"
    return cert


def lasting(root, days, monkeypatch):
    """Certificates with so many days left."""
    with monkeypatch.context() as m:
        m.setattr(renewer, "LIFE", days)
        assert renewer.look(always=True)


def test_what_is_missing_is_made_and_then_left_alone(root):
    assert renewer.look()
    broker, worker = read(root, "broker"), read(root, "worker")
    assert (broker.not_valid_after_utc - broker.not_valid_before_utc).days == 30
    names = broker.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName)
    assert names == ["emqx", "emqx.internal"]
    # Neither can be used as the other.
    use = [c.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value for c in (broker, worker)]
    assert use == [x509.ExtendedKeyUsage([x509.ExtendedKeyUsageOID.SERVER_AUTH]),
                   x509.ExtendedKeyUsage([x509.ExtendedKeyUsageOID.CLIENT_AUTH])]
    assert renewer.look() and (read(root, "broker"), read(root, "worker")) == (broker, worker)


@pytest.mark.parametrize("days, renewed", [(9, True), (11, False)])
def test_it_is_renewed_with_ten_days_left(root, monkeypatch, days, renewed):
    lasting(root, days, monkeypatch)
    old = read(root, "broker")
    assert renewer.look()
    assert (read(root, "broker") != old) is renewed


def test_each_has_a_new_key(root):
    keys = set()
    for _ in range(3):
        assert renewer.look(always=True)
        keys |= {read(root, who).public_key().public_bytes(ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo)
                 for who in renewer.FOR}
    assert len(keys) == 6


def test_one_that_is_no_good_is_replaced(root):
    (root / "broker/broker.pem").write_text("rubbish")
    assert renewer.look()
    old = read(root, "broker")
    for f in (root / "ca").iterdir():
        f.unlink()
    write_pair(root / "ca", "platform", *new_ca("A CA"))        # another, with the same name
    assert renewer.look() and read(root, "broker") != old


def test_the_old_one_stays_when_it_fails(root, monkeypatch):
    lasting(root, 5, monkeypatch)
    old = read(root, "broker")
    with monkeypatch.context() as m:
        m.setattr(renewer.os, "fsync", lambda _: (_ for _ in ()).throw(OSError("the disk is full")))
        assert not renewer.look()
    assert read(root, "broker") == old
    (root / "ca/platform.key").unlink()
    assert not renewer.look() and read(root, "broker") == old
