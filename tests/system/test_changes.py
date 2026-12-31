"""How often a domain of the configuration is changed, and a change that the device doesn't take (demo/changes.py). The
database's own tests of the limit are in experiments/test_schema.py. The minutes are in the database, so the tests move those
back. The worker looks at all devices at once: when one alarm is there, the others would be too."""

import pytest
from conftest import until
from test_health import body, tell

FIRST = {"enabled": True, "interval_s": 5}
LATE, SOON = 16, 14         # minutes, on both sides of the limit


@pytest.fixture
def ready(cloud, device):
    def make(serial):
        d = device(serial)
        cloud.released(serial)
        until(lambda: d.answer == "stored" and d.content("telemetry") == FIRST and cloud.domain(serial)["status"] == "ok")
        d.takes_changes, receive = True, d.core.receive
        d.core.receive = lambda kind, message: receive(kind, message) if kind != "change" or d.takes_changes else None
        return d
    return make


def telemetry(interval_s):
    return {"enabled": True, "interval_s": interval_s}


def waiting(cloud, d, minutes, registered=2):
    """A change that the device hasn't taken for so long, and its registration so long ago."""
    d.takes_changes = False
    assert cloud.configure(d.serial, telemetry(30)) == ("done", None)
    assert cloud.domain(d.serial)["status"] == "pending"
    ago(cloud, d.serial, minutes, registered)


def ago(cloud, serial, minutes, registered):
    cloud.db.execute("UPDATE platform.registration r SET received_at = now() - make_interval(mins => %s) "
                     "FROM platform.device d WHERE d.registration = r.id AND d.serial = %s", (registered, serial))
    cloud.db.execute("UPDATE platform.config_domain SET waits_since = now() - make_interval(mins => %s) "
                     "WHERE serial = %s AND pending_n IS NOT NULL", (minutes, serial))


def alarm(cloud, d):
    return cloud.alarms(d.serial).get("change_waits")


def test_a_domain_is_changed_only_so_often_and_is_still_switched_off(cloud, ready, hasty):
    """CFG-4. The operator is told until when to wait, and nothing is sent."""
    d = ready("T-CHANGE-A")
    for n in range(15):
        assert cloud.configure(d.serial, telemetry(100 + n), by=hasty) == ("done", None)
    until(lambda: d.content("telemetry") == telemetry(114))
    status, why = cloud.operator("PUT", f"/devices/{d.serial}/config/telemetry", {"schema": 1, "content": telemetry(200)})
    assert status == 429 and f"{d.serial} gets at most 15 changes" in why["error"] and "Wait 10 min, until " in why["error"]
    assert cloud.domain(d.serial)["desired"] == telemetry(114)
    assert cloud.configure(d.serial, {"level": 1}, "debug") == ("done", None)       # another domain has its own
    assert cloud.configure(d.serial, {}) == ("done", None)
    until(lambda: d.content("telemetry") == {} and cloud.domain(d.serial)["status"] == "ok")


def test_one_operator_changes_so_many_domains_of_all_devices(cloud, ready, hasty, absent):
    """CFG-4, CMD-5. The others see it, and still can. Switching off is always taken."""
    d = ready("T-CHANGE-D")
    # All but the last not by the API, and done already: the worker has nothing to do for them.
    cloud.db.execute("INSERT INTO platform.request (kind, serial, args, requested_by, state) SELECT 'configure', s, "
                     "'{\"domain\": \"telemetry\", \"content\": {\"interval_s\": 9}}', %s, 'done' FROM unnest(%s::text[]) s",
                     (hasty.name, absent("T-CHANGE-MANY", 59)))
    assert cloud.configure(d.serial, telemetry(30), by=hasty) == ("done", None)
    until(lambda: d.content("telemetry") == telemetry(30))
    status, why = hasty("PUT", f"/devices/{d.serial}/config/telemetry", {"schema": 1, "content": telemetry(40)})
    assert status == 429 and f"{hasty.name} may send at most 60 changes in 10 mins. Wait 10 min, until " in why["error"]
    told = cloud.alarms(f"*{hasty.name}")["operator_limit"]
    assert told["detail"] == why["error"] + ". Is it a script, or somebody else with the password?"
    assert cloud.domain(d.serial)["desired"] == telemetry(30)
    assert cloud.configure(d.serial, {}, by=hasty) == ("done", None)
    until(lambda: d.content("telemetry") == {} and cloud.domain(d.serial)["status"] == "ok")
    assert cloud.configure(d.serial, telemetry(40)) == ("done", None)
    until(lambda: d.content("telemetry") == telemetry(40))


def test_a_decision_is_a_change_too(cloud, ready, hasty):
    """CFG-4"""
    d = ready("T-CHANGE-B")
    for n in range(15):
        assert cloud.configure(d.serial, telemetry(100 + n), by=hasty) == ("done", None)
    until(lambda: d.content("telemetry") == telemetry(114) and cloud.domain(d.serial)["status"] == "ok")
    d.edit("telemetry", telemetry(7))
    seen = until(lambda: (c := cloud.domain(d.serial))["status"] == "drifted" and c["content"] and c)
    path = f"/devices/{d.serial}/config/telemetry/resolve"
    assert cloud.operator("POST", path, {"how": "revert", "reported": seen["reported"]})[0] == 429
    assert cloud.operator.ask("POST", path, {"how": "replace", "content": {}, "reported": seen["reported"]}) == ("done", None)


def test_since_when_a_change_waits(cloud, ready):
    """CFG-5. Neither a new connection nor another change begins it anew: the device still hasn't taken any."""
    d = ready("T-CHANGE-C")
    assert cloud.domain(d.serial)["waits_since"] is None
    d.takes_changes = False
    began = cloud.one("SELECT now()")
    assert cloud.configure(d.serial, telemetry(30)) == ("done", None)
    since = cloud.domain(d.serial)["waits_since"]
    assert since and began <= cloud.one("SELECT %s::timestamptz", since) <= cloud.one("SELECT now()")
    number = "SELECT pending_n FROM platform.config_domain WHERE serial = %s AND domain = 'telemetry'"
    first = cloud.one(number, d.serial)
    d.stop()
    d.start()
    until(lambda: cloud.one(number, d.serial) not in (first, None))
    assert cloud.configure(d.serial, telemetry(40)) == ("done", None)
    assert cloud.domain(d.serial)["waits_since"] == since
    # It takes the first of them, and what waits now is the second.
    receive = d.core.receive
    taken = []

    def one(kind, message):
        if kind != "change" or not taken:
            d.takes_changes = True
            receive(kind, message)
            if kind == "change":
                taken.append(message)
    d.core.receive = one
    later = until(lambda: d.content("telemetry") == telemetry(30) and (c := cloud.domain(d.serial))["status"] == "pending"
                  and c["waits_since"] != since and c["waits_since"], timeout=20)
    assert cloud.one("SELECT %s::timestamptz > %s::timestamptz", later, since)
    d.core.receive = receive
    until(lambda: d.content("telemetry") == telemetry(40) and cloud.domain(d.serial)["waits_since"] is None, timeout=20)


def test_a_change_that_a_connected_device_doesnt_take_is_an_alarm(cloud, ready):
    """CFG-5"""
    first, late, soon, back, away = (ready(f"T-CHANGE-{x}") for x in ("LATE-1", "LATE-2", "SOON", "BACK", "AWAY"))
    waiting(cloud, first, LATE)
    detail = until(lambda: alarm(cloud, first), timeout=90)["detail"]       # the worker may just have begun to listen
    assert "telemetry since " in detail
    waiting(cloud, soon, SOON)
    waiting(cloud, back, LATE, registered=0)
    waiting(cloud, away, SOON)
    tell(cloud, away, body(problems=[{"code": "config_waits", "since_s": 900, "count": 2, "ended_s": 60},
                                     {"code": "door_open", "since_s": 5}]))
    away.stop()
    until(lambda: not cloud.operator("GET", f"/devices/{away.serial}")[1]["online"])
    ago(cloud, away.serial, 24 * 60, 24 * 60)
    waiting(cloud, late, LATE)
    until(lambda: alarm(cloud, late))
    assert not [d.serial for d in (soon, back, away) if alarm(cloud, d)]
    # Told once: an alarm that a person closed doesn't come again for the same wait. The other one says when it is over.
    assert cloud.operator("POST", f"/alarms/{alarm(cloud, late)['id']}/close")[0] == 200
    first.takes_changes = True
    until(lambda: alarm(cloud, first)["detail"].startswith("Over, "), timeout=30)
    assert cloud.domain(first.serial)["waits_since"] is None and first.content("telemetry") == telemetry(30)
    assert not alarm(cloud, late) and cloud.domain(late.serial)["status"] == "pending"
    # `away` stays as it is: tests/browser.py looks for what the page says of it.


def test_a_device_that_takes_no_more_changes_says_so(cloud, ready):
    """CFG-5. Its health report says `config_waits`. What that means, and what to do, is on its page: tests/browser.py looks."""
    d = ready("T-CHANGE-FULL")
    waiting(cloud, d, 2)
    tell(cloud, d, body(problems=[{"code": "config_waits", "since_s": 120, "count": 3}]))
    assert cloud.alarms(d.serial)["problem"]["detail"] == "it reports: config_waits" and not alarm(cloud, d)
