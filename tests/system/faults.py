"""./demo.sh break and repair, with the real client. test.sh runs `released`,
breaks DEMO-0001's modem and DEMO-0002's sensor, runs the test of each, lets
DEMO-0001 publish too much and sends DEMO-0002 too many changes, repairs both
and runs `repaired`. The client sends
its first report at a random moment within a minute. If that was too soon to
tell of the fault, the test ends with TOO_SOON, and test.sh breaks the device
again."""

import base64
from pathlib import Path

import dcbor
import pytest
from conftest import until

MODEM, SENSOR = "DEMO-0001", "DEMO-0002"
TOO_SOON = 9


def newest(cloud, serial):
    reports = cloud.operator("GET", f"/devices/{serial}/health-reports?limit=1")[1]
    return reports[0] if reports else None


def state(serial):
    return Path(f"/state/health-{serial}")


def registration(cloud, serial):
    """Its newest one's number, once we know its configuration too."""
    return cloud.one("SELECT r.id FROM platform.device d JOIN platform.registration r ON r.id = d.registration "
                     "WHERE d.serial = %s AND r.config_known", serial)


def remember(cloud, serial):
    state(serial).write_text((newest(cloud, serial) or {}).get("received_at", ""))
    Path(f"/state/registered-{serial}").write_text(str(registration(cloud, serial)))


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


def test_too_many_changes_are_told_and_ours_arrives_by_itself(cloud):
    """CFG-5. The client's own limit (its release 0.11.0): 20 changes of a domain at once, and here one a minute after that.
    test.sh sends them, as somebody would who doesn't come by our worker."""
    before = Path(f"/state/registered-{SENSOR}").read_text()
    until(lambda: str(registration(cloud, SENSOR)) not in (before, "None"), timeout=30)
    n, edits = until(lambda: (c := cloud.domain(SENSOR))["status"] != "pending" and c["reported"])
    changes = [{"v": 1, "domain": "telemetry", "schema": 1, "n": n + k, "expect": [n + k - 1, edits if k == 1 else 0],
                "content": dcbor.encode({"enabled": True, "interval_s": 5 if k % 2 else 1})} for k in range(1, 41)]
    each = ", ".join(f'<<"{base64.b64encode(dcbor.encode(c)).decode()}">>' for c in changes)
    new = Path("/state/changes.new")
    new.write_text(f'[emqx:publish(emqx_message:make(<<"somebody">>, 1, <<"c2d/{SENSOR}/cfg/change">>, base64:decode(B))) '
                   f"|| B <- [{each}]].")
    new.rename("/state/changes")
    # It took 20 of them, and says so within half a minute: its answers are limited too. We never asked for any of it.
    seen = until(lambda: (c := cloud.domain(SENSOR))["reported"] == [n + 20, 0] and c["status"] == "unknown_base" and c,
                 timeout=45)
    assert seen["content"] == {"enabled": True, "interval_s": 1}
    ours = {"enabled": True, "interval_s": 2}
    assert cloud.operator.ask("POST", f"/devices/{SENSOR}/config/telemetry/resolve",
                              {"how": "replace", "reported": seen["reported"], "content": ours}) == ("done", None)
    waits = cloud.domain(SENSOR)
    assert waits["status"] == "pending" and waits["waits_since"] and waits["content"] != ours
    r = next_one(cloud, SENSOR)
    if not r["body"]["problems"]:
        pytest.exit("the report was before the changes", returncode=TOO_SOON)
    assert r["restarted"] and [p["code"] for p in r["body"]["problems"]] == ["config_waits"]
    assert cloud.operator("GET", f"/devices/{SENSOR}")[1]["health"] == "problem"
    assert cloud.alarms(SENSOR)["problem"]["detail"] == "it reports: config_waits"
    c = until(lambda: (c := cloud.domain(SENSOR))["content"] == ours and c, timeout=75)
    assert c["status"] == "ok" and c["waits_since"] is None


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
