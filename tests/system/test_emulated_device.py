"""The client's firmware on an emulated board, started by its boot loader,
against the whole demo."""

import time

from conftest import until

ONE = "FW-0001"


def readings(cloud):
    return cloud.one("SELECT count(*) FROM telemetry.reading WHERE serial = %s AND name = 'temp_mc'", ONE)


def shown(cloud):
    return cloud.operator("GET", f"/devices/{ONE}")[1]


def test_from_held_to_released_and_back(cloud):
    until(lambda: shown(cloud)["registration"], timeout=30)
    d = shown(cloud)
    assert (d["access"], d["online"], d["registration"]["answer"]) == ("limited", True, "hold")
    # The version is the signed image's, so the boot loader started it.
    assert cloud.one("SELECT r.body->'app'->>'version' FROM platform.registration r JOIN platform.device d "
                     "ON d.registration = r.id WHERE d.serial = %s", ONE) == "1.0.0"
    waiting = cloud.command(ONE, {"do": "ping", "expires_in_s": 60})
    time.sleep(1)
    assert cloud.command_state(ONE, waiting)["state"] == "waiting" and readings(cloud) == 0
    cloud.released(ONE)
    assert until(lambda: cloud.command_state(ONE, waiting)["answer"])["do"] == "ping"
    until(lambda: readings(cloud) > 0, timeout=20)
    # Held again: it comes back by itself, and is quiet.
    assert cloud.change(ONE, "hold") == ("done", None)
    until(lambda: shown(cloud)["online"] and shown(cloud)["registration"]["answer"] == "hold", timeout=30)
    n = readings(cloud)
    time.sleep(6)       # longer than its interval, 5 s
    assert readings(cloud) == n
    cloud.released(ONE)
    until(lambda: readings(cloud) > n, timeout=20)
    assert not cloud.alarms(ONE)
