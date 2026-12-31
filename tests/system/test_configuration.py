"""The reconciled model, end to end, with a device that takes local edits (CFG).
The model's own 368 scenarios are run by experiments/poc.sh."""

import time

from conftest import until

OURS, THEIRS = {"enabled": True, "interval_s": 5}, {"enabled": True, "interval_s": 30}


def ready(cloud, device, serial):
    d = device(serial)
    cloud.released(serial)
    until(lambda: d.answer == "stored" and d.content("telemetry") == OURS and cloud.domain(serial)["status"] == "ok")
    return d


def resolve(cloud, serial, how, reported=None, **more):
    return cloud.operator.ask("POST", f"/devices/{serial}/config/telemetry/resolve",
                              {"how": how, "reported": reported or cloud.domain(serial)["reported"], **more})


def drifted(cloud, device, serial):
    d = ready(cloud, device, serial)
    assert d.edit("telemetry", THEIRS) == "ok"
    seen = until(lambda: (c := cloud.domain(serial))["status"] == "drifted" and c["content"] and c)
    assert (seen["content"], seen["desired"]) == (THEIRS, OURS)
    return d


def test_drift_is_shown_and_adopted(cloud, device):
    d = drifted(cloud, device, "T-CFG-1")
    assert cloud.one("SELECT event->>'licence' FROM platform.config_edit WHERE serial = %s", d.serial) == "DEMO-LICENCE"
    assert resolve(cloud, d.serial, "adopt") == ("done", None)
    until(lambda: (c := cloud.domain(d.serial))["status"] == "ok" and c["desired"] == THEIRS)
    assert d.content("telemetry") == THEIRS


def test_drift_is_put_back(cloud, device):
    d = drifted(cloud, device, "T-CFG-2")
    assert resolve(cloud, d.serial, "revert") == ("done", None)
    until(lambda: d.content("telemetry") == OURS and cloud.domain(d.serial)["status"] == "ok")


def test_a_decision_about_something_older_is_refused(cloud, device):
    d = drifted(cloud, device, "T-CFG-3")
    looked_at = cloud.domain(d.serial)["reported"]
    d.edit("telemetry", {"enabled": False})
    until(lambda: cloud.domain(d.serial)["reported"] != looked_at)
    state, why = resolve(cloud, d.serial, "revert", looked_at)
    assert state == "failed" and "Look again" in why
    until(lambda: cloud.domain(d.serial)["status"] == "drifted")        # its content has come
    state, why = cloud.operator.ask("PUT", f"/devices/{d.serial}/config/telemetry", {"schema": 1, "content": OURS})
    assert state == "failed" and "decide" in why


def test_no_change_is_taken_while_a_technicians_is_on_its_way(cloud, device):
    """The device says that it has something new, and what it is comes a moment later. A change in between was answered with
    `done`, and then somebody had to decide all the same. Found by the test above, which was once fast enough."""
    d = ready(cloud, device, "T-CFG-6")
    new = {"enabled": True, "interval_s": 1000 + int(time.time()) % 2000}       # the cloud fetches only what no device had before
    publish, kept = d.publish, []
    d.publish = lambda rest, *more: kept.append((rest, *more)) if rest == "cfg/content" else publish(rest, *more)
    assert d.edit("telemetry", new) == "ok"
    until(lambda: cloud.domain(d.serial)["status"] == "fetching" and kept)
    state, why = cloud.configure(d.serial, {"enabled": True, "interval_s": 9})
    assert state == "failed" and "on its way" in why
    d.publish = publish
    publish(*kept[0])
    seen = until(lambda: (c := cloud.domain(d.serial))["status"] == "drifted" and c)
    assert (seen["content"], seen["desired"]) == (new, OURS) and d.content("telemetry") == new


def test_both_changed_it_is_a_conflict_and_is_replaced(cloud, device):
    d = ready(cloud, device, "T-CFG-4")
    d.stop()
    until(lambda: not cloud.operator("GET", f"/devices/{d.serial}")[1]["online"])
    assert cloud.configure(d.serial, {"enabled": True, "interval_s": 7}) == ("done", None)
    d.edit("telemetry", THEIRS)
    d.start()
    until(lambda: cloud.domain(d.serial)["status"] == "conflict")
    new = {"enabled": True, "interval_s": 9}
    assert resolve(cloud, d.serial, "replace", content=new) == ("done", None)
    until(lambda: d.content("telemetry") == new and cloud.domain(d.serial)["status"] == "ok")


def test_what_the_device_cant_take_is_refused_at_once(cloud, device):
    d = ready(cloud, device, "T-CFG-5")
    assert "larger" in cloud.configure(d.serial, {"x": "a" * 5000})[1]
    assert "hasn't reported" in cloud.configure(d.serial, {}, "nosuch")[1]
    assert "float" in cloud.configure(d.serial, {"interval_s": 1.5})[1]
