"""How much may be sent down, and a device that says it is too much. The database's own tests are in
experiments/test_schema.py."""

import queue
import secrets
import time

import pytest
from conftest import MADE, Api, until

PING = {"do": "ping"}


@pytest.fixture
def hasty(cloud):
    """An operator of this test's own, as each has its own limits."""
    name = f"hasty-{secrets.token_hex(4)}"
    cloud.db.execute("INSERT INTO platform.operator SELECT %s, password_hash, true, false, true FROM platform.operator "
                     "WHERE name = 'operator'", (name,))
    MADE["operators"][name] = MADE["operators"]["operator"]
    api = Api(name)
    api.name = name
    return api


@pytest.fixture
def absent(cloud):
    """Devices that were never connected."""
    def make(name, n):
        cloud.db.execute("INSERT INTO platform.device (serial, expected) SELECT %s || '-' || n, true "
                         "FROM generate_series(1, %s) n", (name, n))
        return [f"{name}-{i}" for i in range(1, n + 1)]
    return make


def send(who, serial, body):
    status, answer = who("POST", f"/devices/{serial}/commands", body)
    return status, answer.get("error", "")


def refusals(cloud, name):
    return cloud.db.execute("SELECT serial, detail->>'why' FROM platform.audit WHERE actor = %s AND action = 'too_many_refused'",
                            (name,)).fetchall()


def test_one_device_gets_so_many_commands_and_is_still_made_safe(cloud, hasty, absent):
    """CMD-3"""
    [serial] = absent("T-SEND-A", 1)
    assert {send(hasty, serial, PING)[0] for _ in range(10)} == {202}
    status, why = send(hasty, serial, PING)
    assert status == 429 and f"{serial} gets at most 10" in why
    assert send(cloud.operator, serial, {"do": "led", "on": True})[0] == 429       # the device counts them all together
    assert send(hasty, serial, {"do": "led", "on": False})[0] == 202
    assert hasty.ask("POST", f"/devices/{serial}/access", {"action": "hold", "reason": "a test"}) == ("done", None)
    assert cloud.one("SELECT count(*) FROM platform.command WHERE serial = %s", serial) == 11
    # Who tries again and again doesn't fill the audit.
    assert {send(hasty, serial, PING)[0] for _ in range(5)} == {429}
    assert refusals(cloud, hasty.name) == [(serial, why)]


def test_one_operator_sends_so_many_to_all_devices(cloud, hasty, absent):
    """CMD-3. The others still can."""
    *six, seventh = absent("T-SEND-B", 7)
    # All but the last not by the API: each would be a line in the audit, whose newest 200 other tests read.
    cloud.db.execute("INSERT INTO platform.command (serial, body, created_by, expires_at) SELECT s, '{\"do\": \"ping\"}', %s, "
                     "now() + interval '1 minute' FROM unnest(%s::text[]) s, generate_series(1, 10) n "
                     "WHERE (s, n) <> (%s, 10)", (hasty.name, six, six[0]))
    assert send(hasty, six[0], PING)[0] == 202
    status, why = send(hasty, seventh, PING)
    assert status == 429 and f"{hasty.name} may send at most 60" in why
    assert send(cloud.operator, seventh, PING)[0] == 202


def test_one_device_is_restarted_only_so_often(cloud, hasty, absent):
    """CMD-3"""
    [serial] = absent("T-SEND-C", 1)
    for _ in range(3):
        assert hasty("POST", f"/devices/{serial}/orders", {"op": "restart"})[0] == 202
        cloud.db.execute("UPDATE platform.maintenance_order SET state = 'done', sent_at = now(), finished_at = now() "
                         "WHERE serial = %s AND finished_at IS NULL", (serial,))
    status, why = hasty("POST", f"/devices/{serial}/orders", {"op": "restart"})
    assert status == 429 and f"{serial} gets at most 3" in why["error"]
    assert refusals(cloud, hasty.name) == [(serial, why["error"])]


def seen(d, seconds):
    """The IDs of the commands that come within this time."""
    end, got = time.monotonic() + seconds, set()
    while (left := end - time.monotonic()) > 0:
        try:
            got.add(d.commands.get(timeout=left)["id"])
        except queue.Empty:
            break
    return got


def test_a_device_that_refuses_some_is_an_alarm_and_its_others_wait(cloud, device):
    """CMD-4. What the client's reference application answers since the release after 0.9.0: once, and then nothing."""
    d = device("T-SEND-D")
    cloud.released(d.serial)
    until(lambda: d.answer == "stored")
    d.reply_to_commands = False
    refused, waits, off = (cloud.command(d.serial, c).replace("-", "") for c in (
        PING, {"do": "led", "on": True}, {"do": "led", "on": False}))
    assert seen(d, 3) == {refused, waits, off}
    d.publish("reply", {"do": "ping", "id": refused, "error": "too_often"}, qos=1)
    alarm = until(lambda: cloud.alarms(d.serial).get("commands_refused"))
    assert "too many" in alarm["detail"] and "never sent" not in alarm["detail"]
    seen(d, 1)                      # what was on its way
    assert seen(d, 4) == {off}      # again each second, but for the pause
    said = {c["id"].replace("-", ""): (c["state"], c["answer"] and c["answer"].get("error"))
            for c in cloud.operator("GET", f"/devices/{d.serial}/commands")[1]}
    assert said == {refused: ("answered", "too_often"), waits: ("sent", None), off: ("sent", None)}


def test_a_device_that_refuses_a_command_we_never_sent(cloud, device):
    """Then somebody else sends it commands."""
    d, other = device("T-SEND-E"), device("T-SEND-F")
    for x in (d, other):
        cloud.released(x.serial)
        until(lambda x=x: x.answer == "stored")
    others = cloud.command(other.serial, PING).replace("-", "")
    d.publish("reply", {"do": "ping", "id": others, "error": "too_often"}, qos=1)
    alarm = until(lambda: cloud.alarms(d.serial).get("commands_refused"))
    assert "never sent" in alarm["detail"] and others in alarm["detail"]
    assert not cloud.alarms(other.serial)
