"""Experiment 1, second half: PostgreSQL is stopped."""
from client import Client


def test_nothing_is_allowed_without_the_database():
    d = Client("device-SN-1")
    assert not d.pub("d2c/SN-1/register") and not d.sub("c2d/SN-1/#") and not d.pub("d2c/SN-1/telemetry")
    d.close()
