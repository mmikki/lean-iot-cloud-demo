"""The client's firmware on an emulated board gets new software from this cloud."""

import pytest
from conftest import until

BOARD = "FW-0002"


def shown(cloud):
    return cloud.operator("GET", f"/devices/{BOARD}")[1]


@pytest.fixture(scope="module", autouse=True)
def three_releases(cloud):
    """Made by test.sh: 1.1.0; 1.2.0, which doesn't start; 1.3.0, which shuts the older ones out."""
    until(lambda: len(cloud.operator("GET", "/releases")[1]) == 3, timeout=60)
    until(lambda: shown(cloud)["registration"], timeout=30)


def test_a_held_device_is_updated(cloud):
    assert (shown(cloud)["access"], shown(cloud)["version"]) == ("limited", "1.0.0")
    ident = cloud.update(BOARD, "1.1.0")
    until(lambda: cloud.order_state(BOARD, ident) == "installed", timeout=90)
    assert (shown(cloud)["access"], shown(cloud)["version"]) == ("limited", "1.1.0")
    done = [a["action"] for a in cloud.operator("GET", f"/audit?serial={BOARD}")[1]]
    assert [a for a in done if a.startswith("update")] == ["update_installed", "update_trial"]
    # The real board says why it started, and it is counted once, though it registered again when it had confirmed the version.
    assert cloud.db.execute("SELECT reason, n FROM platform.restart WHERE serial = %s", (BOARD,)).fetchall() == [("reset", 1)]


def test_a_version_that_doesnt_start_goes_back(cloud):
    cloud.released(BOARD)
    ident = cloud.update(BOARD, "1.2.0")
    until(lambda: cloud.order_state(BOARD, ident) == "went_back", timeout=150)
    assert shown(cloud)["version"] == "1.1.0"
    alarms = until(lambda: cloud.alarms(BOARD))
    assert "went back" in alarms["rollout_stopped"]["detail"] and set(alarms) == {"rollout_stopped"}


def test_an_update_with_no_way_back_must_be_meant(cloud):
    status, why = cloud.maintainer("POST", "/rollouts", {"version": "1.3.0", "devices": [BOARD]})
    assert status == 409 and "for good" in why["error"]
    ident = cloud.update(BOARD, "1.3.0", no_way_back=True)
    until(lambda: cloud.order_state(BOARD, ident) == "installed", timeout=90)
    assert cloud.maintainer("POST", "/rollouts", {"version": "1.2.0", "devices": [BOARD]})[0] == 409


@pytest.mark.parametrize("serial", [BOARD, "DEMO-0002"])
def test_a_restart(cloud, serial):
    until(lambda: cloud.operator("GET", f"/devices/{serial}")[1]["registration"], timeout=30)
    before = cloud.operator("GET", f"/devices/{serial}")[1]["registration"]["req"]
    ident = cloud.restart(serial)
    until(lambda: cloud.order_state(serial, ident) == "done", timeout=40)
    assert cloud.operator("GET", f"/devices/{serial}")[1]["registration"]["req"] != before
