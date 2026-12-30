"""The health report (docs/health.md), from a device that says what the test wants."""

import json

import pytest
from conftest import until

CLIENT = {"connects": 1, "connect_failures": 0, "ended": {}, "connected_s": 1, "published": 1, "not_published": 0,
          "received": 0, "dropped": 0, "gated": 0}


def body(uptime_s=60, work=None, problems=(), interval_s=3600, **more):
    app = {} if work is None else {"app": dict(zip(("expected", "done"), work, strict=True))}
    return {"v": 1, "uptime_s": uptime_s, "interval_s": interval_s, "client": CLIENT, "problems": list(problems), **app, **more}


def tell(cloud, d, report):
    n = len(reports(cloud, d))
    d.publish("health", report, qos=1)
    until(lambda: len(reports(cloud, d)) == n + 1)


def reports(cloud, d):
    return cloud.operator("GET", f"/devices/{d.serial}/health-reports?limit=200")[1]


def health(cloud, d):
    return cloud.operator("GET", f"/devices/{d.serial}")[1]["health"]


def an_hour_passes(cloud, d, seconds=3600):
    cloud.db.execute("UPDATE telemetry.health_report SET received_at = received_at - make_interval(secs => %s) "
                     "WHERE serial = %s", (seconds, d.serial))
    cloud.db.execute("UPDATE platform.registration SET received_at = received_at - make_interval(secs => %s) "
                     "WHERE serial = %s", (seconds, d.serial))


def test_a_held_devices_report_is_stored(cloud, device):
    d = device("T-HR-HELD")
    assert d.answer == "hold" and health(cloud, d) is None
    tell(cloud, d, body())
    [r] = reports(cloud, d)
    assert r["body"] == body() and (r["restarted"], r["work"]) == (False, None)
    assert health(cloud, d) == "well" and not cloud.alarms(d.serial)
    # And it is still held.
    assert cloud.operator("GET", f"/devices/{d.serial}")[1]["access"] == "limited"


def test_connected_and_not_working_is_an_alarm(cloud, device):
    d = device("T-HR-WORK")
    tell(cloud, d, body(60, (12, 12)))
    assert health(cloud, d) == "well"
    an_hour_passes(cloud, d)
    tell(cloud, d, body(3660, (732, 12)))
    assert reports(cloud, d)[0]["work"] == {"expected": 720, "done": 0}
    assert health(cloud, d) == "not_working" and "none of 720" in cloud.alarms(d.serial)["not_working"]["detail"]
    # Too little to tell: as it was. Then it works again, and the alarm stays, and says so.
    tell(cloud, d, body(3665, (733, 12)))
    assert health(cloud, d) == "not_working"
    tell(cloud, d, body(3670, (734, 13)))
    assert health(cloud, d) == "well" and cloud.alarms(d.serial)["not_working"]["detail"].startswith("Over, it says now.")


def test_a_little_work_missed_is_no_alarm(cloud, device):
    d = device("T-HR-LITTLE")
    tell(cloud, d, body(60, (2, 0)))
    an_hour_passes(cloud, d)
    tell(cloud, d, body(3660, (722, 700)))
    assert health(cloud, d) == "well" and not cloud.alarms(d.serial)


def test_after_a_restart_the_counters_begin_again(cloud, device):
    d = device("T-HR-RESTART")
    tell(cloud, d, body(90000, (18000, 18000)))
    tell(cloud, d, body(40, (8, 0)))
    r = reports(cloud, d)[0]
    assert (r["restarted"], r["work"]) == (True, {"expected": 8, "done": 0}) and health(cloud, d) == "not_working"


def test_problems_are_one_alarm_and_one_that_is_over_is_none(cloud, device):
    d = device("T-HR-PROBLEM")
    tell(cloud, d, body(problems=[{"code": "door_open", "since_s": 900, "ended_s": 610}]))
    assert health(cloud, d) == "well" and not cloud.alarms(d.serial)
    tell(cloud, d, body(70, problems=[{"code": "sensor_read", "since_s": 5}, {"code": "tank_empty", "since_s": 1}]))
    alarms = cloud.alarms(d.serial)
    assert health(cloud, d) == "problem" and list(alarms) == ["problem"]
    assert alarms["problem"]["detail"] == "it reports: sensor_read, tank_empty"
    tell(cloud, d, body(80))
    assert health(cloud, d) == "well" and cloud.alarms(d.serial)["problem"]["detail"].startswith("Over, ")
    # Again: the same alarm, with the new detail.
    tell(cloud, d, body(95, problems=[{"code": "tank_empty", "since_s": 1}]))
    alarm = cloud.alarms(d.serial)["problem"]
    assert (alarm["count"], alarm["detail"]) == (2, "it reports: tank_empty")


def test_a_device_that_refused_some_says_so_in_its_report(cloud, device):
    """CMD-4. Of an order that it refuses it says nothing else."""
    d = device("T-HR-REFUSED")
    tell(cloud, d, body(problems=[{"code": "commands_refused", "since_s": 9, "count": 40},
                                  {"code": "orders_refused", "since_s": 5}]))
    assert cloud.alarms(d.serial)["problem"]["detail"] == "it reports: commands_refused, orders_refused"


def test_silence_is_an_alarm_until_the_next_report(cloud, device):
    d = device("T-HR-SILENT")
    tell(cloud, d, body())
    an_hour_passes(cloud, d, 2 * 3600)      # less than two intervals and 300 s
    late = device("T-HR-SILENT-2")
    tell(cloud, late, body())
    an_hour_passes(cloud, late, 2 * 3600 + 310)
    until(lambda: "no_health" in cloud.alarms(late.serial), timeout=30)
    assert health(cloud, late) == "silent"
    assert health(cloud, d) == "well" and not cloud.alarms(d.serial)
    tell(cloud, late, body(7300))
    assert health(cloud, late) == "well" and cloud.alarms(late.serial)["no_health"]["detail"].startswith("Over, ")


def test_a_device_without_the_module_isnt_silent(cloud, device):
    """T-HR-NEVER has the domain `health`, and never told. T-HR-WITHOUT hasn't."""
    without, never = device("T-HR-WITHOUT"), device("T-HR-NEVER", more=("health",))
    until(lambda: cloud.domain(never.serial, "health"))
    for d in (without, never):
        an_hour_passes(cloud, d, 2 * 3600 + 310)
    until(lambda: "no_health" in cloud.alarms(never.serial), timeout=30)
    assert health(cloud, without) is None and "no_health" not in cloud.alarms(without.serial)


def test_a_change_to_a_longer_interval_is_no_silence(cloud, device):
    d, other = device("T-HR-LONGER", more=("health",)), device("T-HR-SHORT")
    for x in (d, other):
        tell(cloud, x, body(interval_s=300))
    until(lambda: cloud.domain(d.serial, "health"))
    assert cloud.configure(d.serial, {"interval_s": 3600}, "health") == ("done", None)
    until(lambda: cloud.domain(d.serial, "health")["content"] == {"interval_s": 3600})
    for x in (d, other):
        an_hour_passes(cloud, x, 1000)
    until(lambda: "no_health" in cloud.alarms(other.serial), timeout=30)
    assert health(cloud, d) == "well"


def test_a_newer_devices_report_is_taken(cloud, device):
    d = device("T-HR-NEWER")
    newer = body(tank={"litres": 4}, client={**CLIENT, "streams": 2, "ended": {"quic": 1}})
    tell(cloud, d, newer)
    assert reports(cloud, d)[0]["body"] == newer and not cloud.alarms(d.serial)


@pytest.mark.parametrize("n, report", list(enumerate([
    b"x", json.dumps(body(work=(5, 5), tank={"a": "x" * 2048})).encode(), body(client={**CLIENT, "connects": "many"}),
    body(problems=[{"code": "<img src=x onerror=alert(1)>", "since_s": 1}]), body(tank={"a": "\0"}),
    json.dumps(body(tank={"a": 1})).replace('"a": 1', '"a": 1e999').encode(),
    json.dumps(body(tank={"a": "\ud800"})).encode()])),
    ids=["not JSON", "too large", "text as a count", "HTML", "a NUL", "a number past all", "half a character"])
def test_a_hostile_report_is_an_alarm_and_not_stored(cloud, device, n, report):
    d = device(f"T-HR-BAD-{n}")
    d.publish("health", report, qos=1)
    until(lambda: "invalid_message" in cloud.alarms(d.serial))
    assert reports(cloud, d) == [] and health(cloud, d) is None
    tell(cloud, d, body())      # the worker goes on


def test_a_flood_keeps_the_newest_thousand(cloud, device):
    d = device("T-HR-FLOOD")
    cloud.db.execute("INSERT INTO telemetry.health_report (serial, received_at, body) SELECT %s, now(), %s "
                     "FROM generate_series(1, 1500)", (d.serial, json.dumps(body())))
    d.publish("health", body(61), qos=1)
    until(lambda: cloud.one("SELECT count(*) FROM telemetry.health_report WHERE serial = %s", d.serial) == 1000)
    assert reports(cloud, d)[0]["body"]["uptime_s"] == 61


def test_no_report_for_another_or_from_who_is_shut_out(cloud, device):
    liar, victim = device("T-HR-LIAR"), device("T-HR-VICTIM")
    liar.mqtt.publish(f"d2c/{victim.serial}/health", json.dumps(body()).encode(), 1)
    until(lambda: "refused_publish" in cloud.alarms(liar.serial))
    assert reports(cloud, victim) == []


@pytest.mark.parametrize("serial, link", [("DEMO-0003", None), ("FW-0003", "ethernet")])
def test_the_clients_own_report(cloud, serial, link):
    """From the client itself, on Linux and in the firmware: within a minute
    and a little of its registration, though nobody has released it."""
    def told():
        return cloud.operator("GET", f"/devices/{serial}/health-reports")[1]
    until(told, timeout=150)
    r = told()[-1]["body"]
    assert r["v"] == 1 and r["interval_s"] == 3600 and r["client"]["connects"] >= 1 and r["problems"] == []
    assert r.get("link", {}).get("type") == link and "cellular" not in r
    assert not {"not_working", "problem", "no_health", "invalid_message"} & cloud.alarms(serial).keys()
