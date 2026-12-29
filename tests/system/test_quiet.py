"""A device that went away, or whose checks stopped: a person is told after 36
hours (demo/quiet.py). The hours are in the database, so the tests move those
back. The worker looks at all devices at once, every LOOK_S seconds: when one
alarm is there, the others would be too."""

import pytest
from conftest import until

LATE, SOON = 37, 35         # hours, on both sides of the limit


@pytest.fixture(autouse=True)
def we_have_listened_for_long(cloud):
    cloud.db.execute("UPDATE platform.worker SET since = now() - interval '40 hours'")


def hours_ago(cloud, serial, hours, *columns):
    for c in columns:
        table, column = c.split(".")
        cloud.db.execute(f"UPDATE platform.{table} SET {column} = {column} - make_interval(hours => %s) WHERE serial = %s",
                         (hours, serial))


def quiet(cloud, serial):
    return cloud.alarms(serial).get("quiet")


def gone(cloud, d, hours=LATE):
    d.stop()
    until(lambda: not cloud.operator("GET", f"/devices/{d.serial}")[1]["online"])
    hours_ago(cloud, d.serial, hours, "device.away_at")


def at_work(cloud, device, serial, checks=True):
    d = device(serial)
    cloud.released(serial)
    until(lambda: d.answer == "stored")
    if checks:
        check(cloud, d)
    return d


def check(cloud, d):
    before = cloud.one("SELECT check_at FROM platform.device WHERE serial = %s", d.serial)
    d.publish("check", {"id": "5f3a90c1"}, qos=1)
    until(lambda: cloud.one("SELECT check_at FROM platform.device WHERE serial = %s", d.serial) != before)


CHECKS = "device.check_at", "registration.received_at", "registration.answered_at"


def test_who_is_quiet_and_who_isnt(cloud, device):
    away, stopped = device("T-QUIET-AWAY"), at_work(cloud, device, "T-QUIET-CHECK")
    fine = {name: device(f"T-QUIET-{name}") for name in ("SOON", "BLOCKED", "HELD")}
    fine["NOCHECK"] = at_work(cloud, device, "T-QUIET-NOCHECK", checks=False)
    fine["REGISTERED"] = at_work(cloud, device, "T-QUIET-REGISTERED")
    # Held again, it sends no checks any more.
    cloud.released("T-QUIET-HELD")
    until(lambda: fine["HELD"].answer == "stored")
    check(cloud, fine["HELD"])
    assert cloud.change("T-QUIET-HELD", "hold") == ("done", None)
    until(lambda: fine["HELD"].answer == "hold")
    # Told of by the factory, and never seen.
    cloud.db.execute("INSERT INTO platform.device (serial, expected) VALUES ('T-QUIET-NEVER', true)")
    assert cloud.change("T-QUIET-BLOCKED", "block") == ("done", None)

    gone(cloud, fine["SOON"], SOON)
    gone(cloud, fine["BLOCKED"])
    for serial in ("T-QUIET-HELD", "T-QUIET-NOCHECK"):
        hours_ago(cloud, serial, LATE, *CHECKS)
    hours_ago(cloud, "T-QUIET-REGISTERED", LATE, "device.check_at")     # it has registered since: that counts too
    hours_ago(cloud, stopped.serial, LATE, *CHECKS)
    gone(cloud, away)
    until(lambda: quiet(cloud, away.serial) and quiet(cloud, stopped.serial), timeout=40)
    assert "hasn't been connected for 36 hours" in quiet(cloud, away.serial)["detail"]
    assert "no check for 36 hours" in quiet(cloud, stopped.serial)["detail"]
    assert not [n for n in (*fine, "NEVER") if quiet(cloud, f"T-QUIET-{n}")]


def test_heard_again(cloud, device):
    """The alarm stays, and says that it is over. One that a person closed doesn't come again for the same silence."""
    back, stopped, closed = device("T-QUIET-BACK"), at_work(cloud, device, "T-QUIET-CHECK-2"), device("T-QUIET-CLOSED")
    hours_ago(cloud, stopped.serial, LATE, *CHECKS)
    gone(cloud, back)
    gone(cloud, closed)
    until(lambda: all(quiet(cloud, d.serial) for d in (back, stopped, closed)), timeout=40)
    assert cloud.operator("POST", f"/alarms/{quiet(cloud, closed.serial)['id']}/close")[0] == 200
    device(back.serial)
    check(cloud, stopped)
    for d in back, stopped:
        until(lambda d=d: quiet(cloud, d.serial)["detail"].startswith("Over, heard again. It was: "), timeout=40)
        assert quiet(cloud, d.serial)["count"] == 1
    assert not quiet(cloud, closed.serial)


def test_our_own_silence_isnt_the_devices(cloud, device):
    """When we were away from the broker for over an hour, the counting starts again."""
    cloud.db.execute("UPDATE platform.worker SET broker_at = now() - interval '2 hours'")
    until(lambda: cloud.one("SELECT since > now() - interval '1 minute' FROM platform.worker"))
    d = device("T-QUIET-OURS")
    gone(cloud, d)
    with pytest.raises(AssertionError):
        until(lambda: quiet(cloud, d.serial), timeout=7)
    cloud.db.execute("UPDATE platform.worker SET since = now() - interval '40 hours'")
    until(lambda: quiet(cloud, d.serial), timeout=40)


def test_many_at_once_are_one_alarm(cloud):
    """The last one here: what is quiet since less than an hour counts."""
    many = [f"T-QUIET-MANY-{i:02}" for i in range(12)]
    try:
        cloud.db.execute("INSERT INTO platform.device (serial, expected, seen_at, away_at) SELECT s, true, now() - interval "
                         "'37 hours', now() - interval '37 hours' FROM unnest(%s::text[]) AS s", (many,))
        all_of_them = until(lambda: quiet(cloud, "*"), timeout=40)
        assert "Look at the cloud and the network first" in all_of_them["detail"] and many[0] in all_of_them["detail"]
        assert not [s for s in many if cloud.alarms(s)]
    finally:
        cloud.db.execute("UPDATE platform.device SET quiet_at = NULL, away_at = NULL WHERE quiet_at IS NOT NULL")
    until(lambda: quiet(cloud, "*")["detail"].startswith("Over, "), timeout=40)
    assert cloud.operator("POST", f"/alarms/{quiet(cloud, '*')['id']}/close")[0] == 200
