"""The real client (iotc-ref), with its key in a token, against the whole demo."""

import time

from conftest import until

ONE, TWO = "DEMO-0001", "DEMO-0002"


def readings(cloud, serial):
    return cloud.one("SELECT count(*) FROM telemetry.reading WHERE serial = %s AND name = 'temp_mc'", serial)


def test_from_held_to_released_and_back(cloud):
    until(lambda: cloud.operator("GET", f"/devices/{ONE}")[1]["registration"])
    d = cloud.operator("GET", f"/devices/{ONE}")[1]
    assert (d["access"], d["online"], d["registration"]["answer"]) == ("limited", True, "hold")
    # Held: a command waits, and nothing is sent.
    waiting = cloud.command(ONE, {"do": "ping", "expires_in_s": 60})
    time.sleep(1)
    assert cloud.command_state(ONE, waiting)["state"] == "waiting" and readings(cloud, ONE) == 0
    # Released: the waiting command gets its answer, and telemetry comes.
    cloud.released(ONE)
    answer = until(lambda: cloud.command_state(ONE, waiting)["answer"])
    assert answer["do"] == "ping"
    led = cloud.command(ONE, {"do": "led", "on": True})
    assert until(lambda: cloud.command_state(ONE, led)["answer"])["on"] is True
    until(lambda: readings(cloud, ONE) > 0)
    series = cloud.operator("GET", f"/devices/{ONE}/telemetry?name=temp_mc")[1]
    assert {"seq", "supply_mv", "temp_mc"} <= set(series["names"]) and 15000 < series["points"][0][1] < 30000
    # Its configuration is changed, and it does as it says.
    assert cloud.operator.ask("PUT", f"/devices/{ONE}/config/telemetry", {"schema": 1, "content": {"enabled": True, "interval_s": 1}}) == ("done", None)
    until(lambda: cloud.domain(ONE)["content"] == {"enabled": True, "interval_s": 1})
    n = readings(cloud, ONE)
    # The new interval counts once the wait under the old one, 5 s, is over.
    until(lambda: readings(cloud, ONE) >= n + 4, timeout=12)
    # Held again: its session ends, it comes back by itself, and is quiet.
    assert cloud.change(ONE, "hold") == ("done", None)
    until(lambda: (d := cloud.operator("GET", f"/devices/{ONE}")[1])["online"] and d["registration"]["answer"] == "hold", timeout=20)
    n = readings(cloud, ONE)
    time.sleep(3)
    assert readings(cloud, ONE) == n
    cloud.released(ONE)
    until(lambda: readings(cloud, ONE) > n)
    assert not cloud.alarms(ONE)


def test_a_change_the_device_refuses_is_not_sent_again(cloud):
    until(lambda: cloud.domain(TWO))
    good = cloud.domain(TWO)["content"]
    assert cloud.operator.ask("PUT", f"/devices/{TWO}/config/telemetry", {"schema": 1, "content": {"enabled": "yes"}}) == ("done", None)
    until(lambda: cloud.domain(TWO)["status"] == "rejected")
    assert "config_rejected" in cloud.alarms(TWO)
    time.sleep(1)
    state = cloud.domain(TWO)
    assert state["content"] == good and state["desired"] is None
