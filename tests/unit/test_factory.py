"""device/factory.py: which of the platform's two CAs is in use, and that nothing goes back to the first."""

import os

import factory
import pytest
from factory import new_ca, write_pair

SECOND_KEY = "second-ca/platform.key"


@pytest.fixture
def out(tmp_path, monkeypatch):
    monkeypatch.setattr(factory, "OUT", tmp_path)
    monkeypatch.setattr(os, "chown", lambda *_: None)
    for where in ("ca", "second-ca"):
        write_pair(tmp_path / where, "platform", *new_ca("A CA"))
    (tmp_path / "ca/done").touch()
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
