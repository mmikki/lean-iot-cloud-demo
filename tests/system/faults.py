"""./demo.sh break and repair, with the real client. test.sh runs `released`,
breaks DEMO-0001's modem and DEMO-0002's sensor, runs the test of each, lets
DEMO-0001 publish too much, repairs both and runs `repaired`. The client sends
its first report at a random moment within a minute. If that was too soon to
tell of the fault, the test ends with TOO_SOON, and test.sh breaks the device
again."""

from pathlib import Path

import pytest
from conftest import until

MODEM, SENSOR = "DEMO-0001", "DEMO-0002"
TOO_SOON = 9


def newest(cloud, serial):
    reports = cloud.operator("GET", f"/devices/{serial}/health-reports?limit=1")[1]
    return reports[0] if reports else None


def state(serial):
    return Path(f"/state/health-{serial}")


def remember(cloud, serial):
    state(serial).write_text((newest(cloud, serial) or {}).get("received_at", ""))


def next_one(cloud, serial, needs_s=0):
    before = state(serial).read_text()
    r = until(lambda: (r := newest(cloud, serial)) and r["received_at"] != before and r, timeout=120)
    remember(cloud, serial)
    if r["body"]["uptime_s"] < needs_s:
        pytest.exit("too soon", returncode=TOO_SOON)
    return r


def get_ready(cloud, serial):
    if cloud.operator("GET", f"/devices/{serial}")[1]["access"] != "released":
        cloud.released(serial)
    # test_real_device left DEMO-0002's telemetry off. And with one a second there is soon something to tell.
    on = {"enabled": True, "interval_s": 1}
    c = until(lambda: cloud.domain(serial))
    if c["status"] == "rejected":
        assert cloud.operator.ask("POST", f"/devices/{serial}/config/telemetry/resolve",
                                  {"how": "replace", "reported": c["reported"], "content": on}) == ("done", None)
    else:
        assert cloud.configure(serial, on) == ("done", None)
    assert cloud.configure(serial, {"interval_s": 300}, "health") == ("done", None)
    until(lambda: cloud.domain(serial, "health")["content"] == {"interval_s": 300})


@pytest.mark.released
def test_both_are_released(cloud):
    for serial in (MODEM, SENSOR):
        get_ready(cloud, serial)
    until(lambda: all(cloud.one("SELECT count(*) FROM telemetry.reading WHERE serial = %s", s) > 0 for s in (MODEM, SENSOR)),
          timeout=60)
    until(lambda: all(newest(cloud, s) for s in (MODEM, SENSOR)), timeout=90)       # to compare with
    for serial in (MODEM, SENSOR):
        remember(cloud, serial)


def test_a_broken_sensor_is_connected_and_not_working(cloud):
    r = next_one(cloud, SENSOR, needs_s=8)
    assert r["restarted"] and [p["code"] for p in r["body"]["problems"]] == ["sensor_read"]
    assert r["work"]["done"] == 0 and r["work"]["expected"] >= 3 and r["body"]["interval_s"] == 300
    d = cloud.operator("GET", f"/devices/{SENSOR}")[1]
    alarms = cloud.alarms(SENSOR)
    assert (d["online"], d["health"]) == (True, "not_working") and "not_working" in alarms
    assert alarms["problem"]["detail"] == "it reports: sensor_read"


def test_a_noisy_modem_has_a_strong_signal_and_a_bad_connection(cloud):
    r = next_one(cloud, MODEM, needs_s=12)["body"]
    assert r["link"]["type"] == "cellular" and r["problems"] == []
    m = r["cellular"]
    assert (m["rsrp_dbm"], m["sinr_db"]) == (-84, -2)
    assert m["pdp_drops"] >= 1 and m["last_loss"]["layer"] == "pdp"


def test_a_flood_stops_in_the_device_and_is_reported(cloud):
    """The client's own limit (its release 0.8.0) and its own problem."""
    r = next_one(cloud, MODEM, needs_s=5)
    assert r["restarted"] and [p["code"] for p in r["body"]["problems"]] == ["publish_limit"]
    d = cloud.operator("GET", f"/devices/{MODEM}")[1]
    assert (d["online"], d["health"]) == (True, "problem")
    assert cloud.alarms(MODEM)["problem"]["detail"] == "it reports: publish_limit"


@pytest.mark.repaired
def test_both_are_well_again(cloud):
    for serial in (MODEM, SENSOR):
        r = next_one(cloud, serial, needs_s=4)
        assert r["restarted"] and r["body"]["problems"] == [] and "cellular" not in r["body"]
        assert r["work"]["done"] == r["work"]["expected"] > 0
        assert cloud.operator("GET", f"/devices/{serial}")[1]["health"] == "well"
    alarms = cloud.alarms(SENSOR)
    assert all(alarms[k]["detail"].startswith("Over, it says now.") for k in ("problem", "not_working"))
    assert cloud.alarms(MODEM)["problem"]["detail"].startswith("Over, it says now.")
