"""Orders and pieces of firmware, with a device that says what the test wants."""

import json
import queue
import uuid

import pytest
from conftest import until

MODEL = {"platform": {"model": "demo-firmware"}}


@pytest.fixture(scope="module", autouse=True)
def releases(cloud):
    until(lambda: len(cloud.operator("GET", "/releases")[1]) == 3, timeout=60)


def says(d, **app):
    """It registers anew, and says this of itself."""
    d.answer = None
    d.publish("register", d.registration(d.core.limits.announce(), app={"version": "1.0.0", **app}, **MODEL))
    return until(lambda: d.answer)


@pytest.fixture
def ordered(cloud, device):
    """A held device that has been sent an update to 1.1.0, and the order's ID."""
    def make(serial):
        d = device(serial)
        says(d)
        ident = cloud.order(serial, op="update", version="1.1.0")
        o = d.orders.get(timeout=5)
        assert o == {"op": "update", "id": ident.replace("-", ""), "version": "1.1.0"}
        return d, ident
    return make


def result(d, ident, what, version="1.0.0"):
    return says(d, version=version, update={"id": ident.replace("-", ""), "version": "1.1.0", "result": what})


def ask(d, version="1.1.0", place="B", at=0, length=512):
    d.publish("fw/get", {"version": version, "place": place, "at": at, "len": length})


def test_the_pieces_are_the_file(cloud, ordered):
    d, ident = ordered("T-FW-1")
    content = cloud.one("SELECT content FROM platform.release_file WHERE (version, place) = ('1.1.0', 'B')")
    for at in (0, 512, len(content) - 100, len(content)):
        ask(d, at=at)
        assert d.pieces.get(timeout=5) == (f"fw/1.1.0/B/{at}", content[at:at + 512])
    assert cloud.order_state(d.serial, ident) == "taken"


def test_only_who_was_ordered_gets_them(cloud, ordered, device):
    d, ident = ordered("T-FW-2")
    other = device("T-FW-3")
    ask(other)                          # no order
    ask(d, version="1.3.0")             # another version than its own
    ask(d)
    assert d.pieces.get(timeout=5)[0] == "fw/1.1.0/B/0"
    assert d.pieces.empty() and other.pieces.empty()
    result(d, ident, "refused")
    ask(d)                              # over
    with pytest.raises(queue.Empty):
        d.pieces.get(timeout=1)


@pytest.mark.parametrize("n, question", list(enumerate([
    {"version": "../1.1.0", "place": "B", "at": 0, "len": 512}, {"version": "1.1.0", "place": "C", "at": 0, "len": 512},
    {"version": "1.1.0", "place": ["B"], "at": 0, "len": 512},
    {"version": "1.1.0", "place": "B", "at": -1, "len": 512}, {"version": "1.1.0", "place": "B", "at": 0, "len": 4097},
    {"version": "1.1.0", "place": "B", "at": 0, "len": True}, {"version": "1.1.0", "place": "B", "at": 2**70, "len": 1},
    {"version": 1, "place": "B", "at": 0, "len": 1}, {}])))
def test_a_hostile_question(cloud, ordered, n, question):
    d, _ = ordered(f"T-FW-BAD-{n}")
    d.publish("fw/get", question)
    until(lambda: "invalid_message" in cloud.alarms(d.serial))
    assert d.pieces.empty()


def test_a_lost_order_goes_again_with_its_id(cloud, ordered):
    d, ident = ordered("T-ORDER-1")
    assert d.orders.get(timeout=5)["id"] == ident.replace("-", "")
    ask(d)                              # it has it: not again
    until(lambda: cloud.order_state(d.serial, ident) == "taken")
    while not d.orders.empty():
        d.orders.get()
    with pytest.raises(queue.Empty):
        d.orders.get(timeout=3)
    assert cloud.maintainer("POST", f"/devices/{d.serial}/orders", {"op": "restart"})[0] == 409      # one at a time


def test_the_trial_is_answered_and_then_installed(cloud, ordered):
    d, ident = ordered("T-ORDER-2")
    assert result(d, ident, "trial", "1.1.0") == "hold" and cloud.order_state(d.serial, ident) == "trial"
    result(d, ident, "installed", "1.1.0")
    assert cloud.order_state(d.serial, ident) == "installed" and not cloud.alarms(d.serial)
    result(d, ident, "went_back")       # damaged later: the old one is the rescue
    assert cloud.order_state(d.serial, ident) == "went_back" and "update_failed" in cloud.alarms(d.serial)


def test_one_that_failed_goes_once_more(cloud, ordered):
    d, first = ordered("T-ORDER-3")
    result(d, first, "failed")
    assert cloud.order_state(d.serial, first) == "failed" and not cloud.alarms(d.serial)
    while (o := d.orders.get(timeout=5))["id"] == first.replace("-", ""):
        pass
    second = str(uuid.UUID(o["id"]))
    assert cloud.orders(d.serial)[0]["again_for"] == first
    result(d, second, "failed")
    assert len(cloud.orders(d.serial)) == 2 and "twice" in cloud.alarms(d.serial)["update_failed"]["detail"]


def test_a_result_without_its_id(cloud, ordered):
    """The device's storage refused to keep it."""
    d, ident = ordered("T-ORDER-4")
    says(d, version="1.1.0", update={"id": "-", "version": "1.1.0", "result": "trial"})
    assert cloud.order_state(d.serial, ident) == "trial"


def test_silence_is_an_alarm_and_a_late_word_counts(cloud, ordered):
    d, ident = ordered("T-ORDER-5")
    cloud.db.execute("UPDATE platform.maintenance_order SET sent_at = now() - interval '91 minutes' WHERE id = %s", (ident,))
    until(lambda: cloud.order_state(d.serial, ident) == "no_word")
    assert "update_failed" in cloud.alarms(d.serial)
    cloud.order(d.serial, op="restart")
    result(d, ident, "trial", "1.1.0")      # another order is open: not two, and the trial is answered
    assert cloud.order_state(d.serial, ident) == "no_word"
    result(d, ident, "installed", "1.1.0")
    assert cloud.order_state(d.serial, ident) == "installed"


def test_what_a_device_makes_up_changes_nothing(cloud, ordered):
    d, ident = ordered("T-ORDER-6")
    e, other = ordered("T-ORDER-7")
    for app in ({"update": {"id": other.replace("-", ""), "version": "1.1.0", "result": "installed"}}, {"update": []},
                {"update": {"id": {}, "result": []}}, {"update": {"id": "-", "version": {}, "result": "trial"}},
                {"last_order": 7}, {"last_order": ident.replace("-", "")}, {"update": {"id": "x" * 32, "result": "trial"}}):
        assert says(d, **app) == "hold", app
    assert (cloud.order_state(d.serial, ident), cloud.order_state(e.serial, other)) == ("sent", "sent")
    assert not cloud.alarms(d.serial)


def test_a_shut_out_or_absent_device_is_sent_nothing_and_the_order_expires(cloud, device):
    d = device("T-ORDER-8")
    says(d)
    d.stop()
    until(lambda: not cloud.operator("GET", f"/devices/{d.serial}")[1]["online"])
    ident = cloud.order(d.serial, op="update", version="1.1.0", expires_in_s=2)
    until(lambda: cloud.order_state(d.serial, ident) == "expired")
    assert cloud.orders(d.serial)[0]["attempts"] == 0
    assert json.dumps(cloud.alarms(d.serial)) == "{}"


def test_a_device_of_another_model_is_offered_nothing(cloud, device):
    d = device("T-ORDER-9")
    status, why = cloud.maintainer("POST", f"/devices/{d.serial}/orders", {"op": "update", "version": "1.1.0"})
    assert status == 409 and "demo-firmware" in why["error"]
