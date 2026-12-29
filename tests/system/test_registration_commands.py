import time

import dcbor
import recon
from conftest import until


def stored(cloud, serial):
    return cloud.db.execute("SELECT req, answer FROM platform.registration WHERE serial = %s ORDER BY id", (serial,)).fetchall()


def test_a_resent_registration_is_stored_once_and_answered_again(cloud, device):
    """REG-1. The answer is sent after it is stored: whoever has the answer finds the row."""
    d = device("T-REG-1")
    assert d.answer == "hold" and stored(cloud, d.serial) == [(d.req, "hold")]
    body = d.registration(d.core.limits.announce())
    for _ in range(2):
        d.answer = None
        d.publish("register", body)
        until(lambda: d.answer == "hold")
    assert [r for r, _ in stored(cloud, d.serial)].count(body["req"]) == 1


def test_a_released_device_with_an_old_configuration_is_held_until_it_is_right(cloud, device):
    d = device("T-SYNC-CFG")
    cloud.released(d.serial)
    until(lambda: d.answer == "stored")
    d.stop()
    until(lambda: not cloud.operator("GET", f"/devices/{d.serial}")[1]["online"])
    new = {"enabled": True, "interval_s": 8}
    assert cloud.operator.ask("PUT", f"/devices/{d.serial}/config/telemetry", {"schema": 1, "content": new}) == ("done", None)
    answers = []
    d.on_answer = lambda word: answers.append((word, d.content("telemetry") == new))
    d.start()
    until(lambda: d.answer == "stored")
    assert answers[0] == ("hold", False) and answers[-1] == ("stored", True)


def test_a_device_whose_registration_was_lost_is_stored_all_the_same(cloud, device):
    """At QoS 0 any message may be lost, such as when the broker is just back and the worker isn't. Found by restart.py."""
    d = device("T-REG-LOST")
    cloud.released(d.serial)
    until(lambda: d.answer == "stored")
    d.stop()
    until(lambda: not cloud.operator("GET", f"/devices/{d.serial}")[1]["online"])
    publish, lost = d.publish, []

    def loses_one(rest, payload, qos=0):
        if rest == "register" and not lost:
            lost.append(payload)
        else:
            publish(rest, payload, qos)
    d.publish = loses_one
    d.start()
    until(lambda: lost)
    time.sleep(1)       # what it sent besides has arrived
    d.resend()          # its timer
    until(lambda: d.answer == "stored")


def test_a_device_whose_stored_was_lost_asks_again(cloud, device):
    """The database says `stored`, and the device heard `hold` last. So does the real client ask, until it is stored (REG-14).
    Found by restart.py: the database was stopped between the two, and then the broker refuses what the worker sends."""
    d = device("T-STORED-LOST")
    assert d.answer == "hold"
    receive, lost = d.mqtt.on_message, []

    def loses_one(client, userdata, message):
        if not lost and message.topic.endswith("register/ack") and b'"stored"' in message.payload:
            lost.append(message)
        else:
            receive(client, userdata, message)
    d.mqtt.on_message = loses_one
    cloud.released(d.serial)
    until(lambda: lost)
    time.sleep(1)
    assert d.answer == "hold"
    d.resend()          # its timer
    until(lambda: d.answer == "stored")
    ident = cloud.command(d.serial, {"do": "ping"})
    until(lambda: cloud.command_state(d.serial, ident)["state"] == "answered")


def test_a_device_in_step_is_stored_at_once(cloud, device):
    d = device("T-SYNC-OK")
    cloud.released(d.serial)
    until(lambda: d.answer == "stored")
    announced = {**d.core.limits.announce(), "state": recon.h(dcbor.encode(
        {n: [e["schema"], recon.h(e["content"])] for n, e in d.core.flash["domains"].items()})).hex()}
    answers = []
    d.on_answer = lambda word: answers.append(word)
    d.publish("register", d.registration(announced))
    until(lambda: answers)
    assert answers == ["stored"]


def test_a_device_that_asks_whether_we_hear_it_is_answered(cloud, device):
    d = device("T-CHECK-1")
    cloud.released(d.serial)
    until(lambda: d.answer == "stored")
    d.publish("check", {"id": "5f3a90c1"})
    assert until(lambda: d.checked) == {"id": "5f3a90c1"}


def test_a_serial_number_that_isnt_the_certificates_is_refused(cloud, device):
    """REG-2. It is then held (demo/watch.py): it connects again, and registers as itself."""
    d = device("T-REG-2")
    words = []
    d.on_answer = words.append
    d.publish("register", d.registration(d.core.limits.announce(), serial="DEMO-0001"))
    until(lambda: words == ["refused", "hold"])
    assert "DEMO-0001" in cloud.alarms(d.serial)["serial_mismatch"]["detail"]


def test_only_the_newest_registrations_are_kept(cloud, device):
    d = device("T-REG-3")
    for _ in range(25):
        d.publish("register", d.registration(d.core.limits.announce()))
    until(lambda: stored(cloud, d.serial)[-1][0] == d.req)
    assert len(stored(cloud, d.serial)) == 20


def test_an_unanswered_command_goes_again_with_its_id(cloud, device):
    """CMD-2"""
    d = device("T-CMD-1")
    cloud.released(d.serial)
    until(lambda: d.answer == "stored")
    d.reply_to_commands = False
    ident = cloud.command(d.serial, {"do": "ping"})
    first, again = d.commands.get(timeout=5), d.commands.get(timeout=5)
    assert first == again and first["id"] == ident.replace("-", "")
    assert cloud.command_state(d.serial, ident)["state"] == "sent"
    d.reply_to_commands = True
    assert until(lambda: cloud.command_state(d.serial, ident)["state"] == "answered")
    assert cloud.command_state(d.serial, ident)["attempts"] >= 3


def test_a_command_expires(cloud, device):
    d = device("T-CMD-2")
    cloud.released(d.serial)
    until(lambda: d.answer == "stored")
    d.reply_to_commands = False
    ident = cloud.command(d.serial, {"do": "ping", "expires_in_s": 1})
    until(lambda: cloud.command_state(d.serial, ident)["state"] == "expired")
    while not d.commands.empty():
        d.commands.get()
    time.sleep(3)
    assert d.commands.empty()


def test_nobody_else_can_answer_a_command(cloud, device):
    d, other = device("T-CMD-3"), device("T-CMD-4")
    for x in (d, other):
        cloud.released(x.serial)
        until(lambda x=x: x.answer == "stored")
    d.reply_to_commands = False
    ident = cloud.command(d.serial, {"do": "ping"})
    other.publish("reply", {"id": d.commands.get(timeout=5)["id"], "do": "ping", "forged": True})
    time.sleep(1)
    assert cloud.command_state(d.serial, ident)["answer"] is None


def test_a_held_device_gets_no_command(cloud, device):
    """CMD-1"""
    d = device("T-CMD-5")
    ident = cloud.command(d.serial, {"do": "ping", "expires_in_s": 2})
    until(lambda: cloud.command_state(d.serial, ident)["state"] == "expired")
    assert d.commands.empty() and cloud.command_state(d.serial, ident)["attempts"] == 0
