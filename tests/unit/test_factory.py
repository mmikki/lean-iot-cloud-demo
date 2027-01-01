"""device/factory.py: which of the platform's CAs is in use, whom a release shall trust, and that nothing goes back."""

import json
import os

import factory
import pytest
from cryptography import x509
from factory import new_ca, write_pair

SECOND_KEY = "second-ca/platform.key"


@pytest.fixture
def out(tmp_path, monkeypatch):
    monkeypatch.setattr(factory, "OUT", tmp_path)
    monkeypatch.setattr(os, "chown", lambda *_: None)
    for where in ("ca", "second-ca"):
        write_pair(tmp_path / where, "platform", *new_ca("A CA"))
    write_pair(tmp_path / "ca", "gateways", *new_ca("A CA"))
    (tmp_path / "ca/done").touch()
    factory.cas_in_use()
    factory.for_the_renewer()
    return tmp_path


def renewers(out):
    """Whose key the renewer has: in full, and only that."""
    has = {f: (out / f"tls/ca/platform.{f}").read_bytes() for f in ("key", "pem")}
    assert len(list((out / "tls/ca").iterdir())) == 2
    return next(where for where in ("ca", "second-ca")
                if all((out / where / f"platform.{f}").read_bytes() == has[f] for f in has))


def test_it_is_the_first_until_the_switch_and_then_the_second(out):
    assert renewers(out) == "ca"
    factory.switch_ca()
    assert renewers(out) == "second-ca"
    factory.for_the_renewer()           # as at each ./demo.sh up
    assert renewers(out) == "second-ca"
    factory.switch_ca()                 # once more is not back
    assert renewers(out) == "second-ca"


def test_a_switch_that_was_interrupted_is_finished_by_the_next_start(out, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(factory, "for_the_renewer", lambda: (_ for _ in ()).throw(OSError("the power went")))
        with pytest.raises(OSError):
            factory.switch_ca()
    assert renewers(out) == "ca"
    factory.for_the_renewer()
    assert renewers(out) == "second-ca"


def test_without_a_second_nothing_is_switched(out):
    (out / SECOND_KEY).unlink()
    with pytest.raises(SystemExit):
        factory.switch_ca()
    factory.for_the_renewer()
    assert renewers(out) == "ca"


def told(out):
    """What the maker and the cloud are told of the platform's CAs: each one's state, and where its certificate comes from."""
    cas = json.loads((out / "cas/cas.json").read_text())
    assert [(c["serves"], c["state"]) for c in cas if c["serves"] != "platform"] == [("gateways", "in use")]
    where = {(out / d / "platform.pem").read_text(): d for d in ("ca", "second-ca", "third-ca")
             if (out / d / "platform.pem").exists()}
    return [(where[c["pem"]], c["state"]) for c in cas if c["serves"] == "platform"]


def test_a_release_trusts_the_one_in_use_and_a_spare_and_never_a_stolen_one(out):
    assert told(out) == [("ca", "in use"), ("second-ca", "spare")]
    factory.switch_ca()
    after = [("ca", "stolen"), ("second-ca", "in use"), ("third-ca", "spare")]
    assert told(out) == after
    third = (out / "third-ca/platform.key").read_bytes()
    factory.cas_in_use()                # as at each ./demo.sh up
    factory.switch_ca()
    assert told(out) == after and (out / "third-ca/platform.key").read_bytes() == third


def test_nobody_is_told_a_key(out):
    factory.switch_ca()
    assert [f.name for f in (out / "cas").iterdir()] == ["cas.json"]
    assert "PRIVATE" not in (out / "cas/cas.json").read_text()


@pytest.mark.parametrize("half", ["platform.key", "platform.pem"])
def test_a_third_ca_that_was_made_by_half_is_made_again(out, half):
    """Before anybody was told of it."""
    factory.switch_ca()
    (out / "cas/cas.json").unlink()
    (out / "third-ca" / half).unlink()
    factory.cas_in_use()
    key, pem = ((out / f"third-ca/platform.{f}").read_bytes() for f in ("key", "pem"))
    assert factory.belong_together(key, x509.load_pem_x509_certificate(pem))
    assert told(out)[2] == ("third-ca", "spare")
