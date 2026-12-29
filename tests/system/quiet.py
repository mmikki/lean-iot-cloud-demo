"""The real client goes away, and comes back: test.sh stops the devices for
`away`, and starts them for `back`. The hours are moved back in the database,
as in test_quiet.py."""

import pytest
from conftest import until

ONE, TWO = "DEMO-0001", "DEMO-0002"


def quiet(cloud, serial):
    return cloud.alarms(serial).get("quiet")


@pytest.mark.before
def test_it_asks_whether_we_hear_it(cloud):
    """Released and undisturbed for CHECK_S."""
    until(lambda: cloud.one("SELECT count(check_at) FROM platform.device WHERE serial IN (%s, %s)", ONE, TWO) == 2, timeout=90)


@pytest.mark.away
def test_a_device_that_is_gone(cloud):
    until(lambda: not cloud.operator("GET", f"/devices/{ONE}")[1]["online"], timeout=20)
    assert not quiet(cloud, ONE)
    cloud.db.execute("UPDATE platform.worker SET since = now() - interval '40 hours'")
    cloud.db.execute("UPDATE platform.device SET away_at = away_at - interval '37 hours' WHERE serial = %s", (ONE,))
    until(lambda: quiet(cloud, ONE))
    assert not quiet(cloud, TWO)


@pytest.mark.back
def test_it_is_heard_again(cloud):
    until(lambda: quiet(cloud, ONE)["detail"].startswith("Over, heard again."), timeout=40)
