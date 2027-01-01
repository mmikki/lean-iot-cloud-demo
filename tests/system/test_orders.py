"""Orders, rollouts and pieces of firmware, with a device that says what the test wants."""

import queue
import time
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
        ident = cloud.update(serial, "1.1.0")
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
    content = cloud.one("SELECT content FROM platform.release_file "
                        "WHERE (version, model, place) = ('1.1.0', 'demo-firmware', 'B')")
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
    until(lambda: cloud.rollout(cloud.orders(d.serial)[0]["rollout"])["state"] == "done")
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
    assert len(cloud.orders(d.serial)) == 2 and \
        "twice" in until(lambda: cloud.alarms(d.serial))["rollout_stopped"]["detail"]


def test_a_result_without_its_id(cloud, ordered):
    """The device's storage refused to keep it."""
    d, ident = ordered("T-ORDER-4")
    says(d, version="1.1.0", update={"id": "-", "version": "1.1.0", "result": "trial"})
    assert cloud.order_state(d.serial, ident) == "trial"


def test_silence_is_an_alarm_and_a_late_word_counts(cloud, ordered):
    d, ident = ordered("T-ORDER-5")
    cloud.db.execute("UPDATE platform.maintenance_order SET sent_at = now() - interval '91 minutes' WHERE id = %s", (ident,))
    until(lambda: cloud.order_state(d.serial, ident) == "no_word")
    assert "rollout_stopped" in until(lambda: cloud.alarms(d.serial))
    cloud.restart(d.serial)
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
    ident = cloud.update(d.serial, "1.1.0", expires_in_s=2)
    until(lambda: cloud.order_state(d.serial, ident) == "expired")
    assert cloud.orders(d.serial)[0]["attempts"] == 0
    assert "wasn't there" in until(lambda: cloud.alarms(d.serial))["rollout_stopped"]["detail"]


def test_a_device_of_another_model_is_offered_nothing(cloud, device):
    d = device("T-ORDER-9")
    status, why = cloud.maintainer("POST", "/rollouts", {"version": "1.1.0", "devices": [d.serial]})
    assert status == 409 and "demo-firmware" in why["error"]


# --- Rollouts --------------------------------------------------------------------------


@pytest.fixture
def fleet(device):
    def make(name, n):
        devices = [device(f"T-{name}-{i}") for i in range(n)]
        for d in devices:
            says(d)
        return devices
    return make


def orders_of(cloud, rollout):
    return [d["order"] for d in cloud.rollout(rollout)["devices"]]


def becomes(cloud, d, what, version):
    ident = cloud.orders(d.serial)[0]["id"]
    d.answer = None
    result(d, ident, what, version)


def test_the_first_then_the_rest_a_few_at_a_time(cloud, fleet):
    a, b, c, d = fleet("ROLL-A", 4)
    r = cloud.roll_out("1.1.0", *(x.serial for x in (a, b, c, d)), first=1, at_once=2)
    until(lambda: orders_of(cloud, r) == ["sent", None, None, None])
    becomes(cloud, a, "trial", "1.1.0")
    time.sleep(1.5)
    assert orders_of(cloud, r) == ["trial", None, None, None]       # a trial proves nothing yet
    becomes(cloud, a, "installed", "1.1.0")
    until(lambda: orders_of(cloud, r) == ["installed", "sent", "sent", None])
    becomes(cloud, c, "installed", "1.1.0")
    until(lambda: orders_of(cloud, r) == ["installed", "sent", "installed", "sent"])
    for x in (b, d):
        becomes(cloud, x, "installed", "1.1.0")
    until(lambda: cloud.rollout(r)["state"] == "done")
    # They never report their configuration, which is an alarm if this takes longer than NO_REPORT_S.
    assert not any(set(cloud.alarms(x.serial)) - {"no_report"} for x in (a, b, c, d))


def test_one_that_goes_back_stops_it_until_somebody_decides(cloud, fleet):
    a, b, c = fleet("ROLL-B", 3)
    r = cloud.roll_out("1.1.0", *(x.serial for x in (a, b, c)))
    until(lambda: orders_of(cloud, r)[0] == "sent")
    assert cloud.maintainer("POST", f"/rollouts/{r}/continue")[0] == 409        # it hasn't stopped
    becomes(cloud, a, "went_back", "1.0.0")
    until(lambda: cloud.rollout(r)["state"] == "stopped")
    assert "went back" in cloud.rollout(r)["why"] and "rollout_stopped" in cloud.alarms(a.serial)
    time.sleep(1.5)
    assert orders_of(cloud, r) == ["went_back", None, None] and b.orders.empty() and c.orders.empty()
    for who in (cloud.operator, cloud.releaser):
        assert who("POST", f"/rollouts/{r}/continue")[0] == 403 and who("POST", f"/rollouts/{r}/end")[0] == 403
    assert cloud.maintainer("POST", f"/rollouts/{r}/continue")[0] == 202
    until(lambda: orders_of(cloud, r) == ["went_back", "sent", "sent"])
    for x in (b, c):
        becomes(cloud, x, "installed", "1.1.0")
    until(lambda: cloud.rollout(r)["state"] == "done")
    assert cloud.rollout(r)["devices"][0]["passed"]


def test_what_isnt_sent_is_taken_back(cloud, fleet):
    """Two go first; one is away. The other goes back, so the absent one must
    never get its order, also if it comes back."""
    a, away, c = fleet("ROLL-C", 3)
    away.stop()
    until(lambda: not cloud.operator("GET", f"/devices/{away.serial}")[1]["online"])
    r = cloud.roll_out("1.1.0", *(x.serial for x in (a, away, c)), first=2)
    until(lambda: orders_of(cloud, r) == ["sent", "waiting", None])
    becomes(cloud, a, "went_back", "1.0.0")
    until(lambda: orders_of(cloud, r) == ["went_back", "cancelled", None])
    away.start()
    until(lambda: away.answer)
    time.sleep(1.5)
    assert away.orders.empty()
    assert cloud.maintainer("POST", f"/rollouts/{r}/end")[0] == 202
    until(lambda: cloud.rollout(r)["state"] == "ended")
    assert cloud.maintainer("POST", f"/rollouts/{r}/continue")[0] == 409
    assert cloud.maintainer("POST", f"/rollouts/{r}/end")[0] == 409
    assert away.orders.empty() and c.orders.empty()


def test_ended_by_hand_while_it_goes(cloud, fleet):
    a, b = fleet("ROLL-D", 2)
    r = cloud.roll_out("1.1.0", a.serial, b.serial)
    until(lambda: orders_of(cloud, r)[0] == "sent")
    assert cloud.maintainer("POST", f"/rollouts/{r}/end")[0] == 202
    until(lambda: cloud.rollout(r)["state"] == "ended")
    becomes(cloud, a, "installed", "1.1.0")         # it had its order: what it says is shown
    time.sleep(1.5)
    assert orders_of(cloud, r) == ["installed", None] and b.orders.empty()


def test_a_device_that_has_it_already_is_passed_by(cloud, fleet):
    a, b = fleet("ROLL-E", 2)
    r = cloud.roll_out("1.1.0", a.serial, b.serial)
    until(lambda: orders_of(cloud, r)[0] == "sent")
    says(b, version="1.1.0")            # another way
    becomes(cloud, a, "installed", "1.1.0")
    until(lambda: cloud.rollout(r)["state"] == "done")
    assert orders_of(cloud, r) == ["installed", None] and b.orders.empty()


def test_whoever_loses_the_right_stops_with_it(cloud, fleet):
    a, b = fleet("ROLL-F", 2)
    r = cloud.roll_out("1.1.0", a.serial, b.serial)
    until(lambda: orders_of(cloud, r)[0] == "sent")
    cloud.db.execute("INSERT INTO platform.operator VALUES ('leaver', 'x', false, false, false)")
    cloud.db.execute("UPDATE platform.rollout SET state = 'rest', run_by = 'leaver' WHERE id = %s", (r,))
    until(lambda: cloud.rollout(r)["state"] == "stopped")
    assert "may no longer" in cloud.rollout(r)["why"] and b.orders.empty()


def had_updates(cloud, serial, n):
    """Lately, and all are over."""
    r = cloud.one("INSERT INTO platform.rollout (version, first, at_once, order_lasts, created_by, run_by, state, finished_at) "
                  "VALUES ('1.1.0', 1, 1, '1 hour', 'maintainer', 'maintainer', 'ended', now()) RETURNING id")
    cloud.db.execute("INSERT INTO platform.rollout_device (rollout, serial, position) VALUES (%s, %s, 0)", (r, serial))
    for _ in range(n):
        cloud.db.execute("INSERT INTO platform.maintenance_order (kind, serial, version, created_by, expires_at, rollout, state, "
                         "sent_at, finished_at) VALUES ('update', %s, '1.1.0', 'maintainer', now() + interval '1 hour', %s, "
                         "'refused', now(), now())", (serial, r))


def test_a_device_that_had_too_many_updates_is_ordered_none(cloud, fleet):
    """CMD-3. It would refuse, and say nothing."""
    a, b = fleet("ROLL-H", 2)
    had_updates(cloud, b.serial, 3)
    status, why = cloud.maintainer("POST", "/rollouts", {"version": "1.1.0", "devices": [a.serial, b.serial]})
    assert status == 429 and f"{b.serial} gets at most 3" in why["error"]
    time.sleep(1.5)
    assert a.orders.empty() and not cloud.orders(a.serial)      # nor any of the others


def test_too_many_updates_since_a_rollout_began_stop_it(cloud, fleet):
    a, b = fleet("ROLL-I", 2)
    r = cloud.roll_out("1.1.0", a.serial, b.serial)
    until(lambda: orders_of(cloud, r)[0] == "sent")
    had_updates(cloud, b.serial, 3)
    becomes(cloud, a, "installed", "1.1.0")
    until(lambda: cloud.rollout(r)["state"] == "stopped")
    assert f"{b.serial} gets at most 3" in cloud.rollout(r)["why"] and "rollout_stopped" in cloud.alarms(b.serial)
    assert b.orders.empty()


def test_one_that_failed_goes_once_more_only_if_it_may(cloud, ordered):
    d, first = ordered("T-ORDER-10")
    had_updates(cloud, d.serial, 2)
    result(d, first, "failed")
    until(lambda: "rollout_stopped" in cloud.alarms(d.serial))
    assert len(cloud.orders(d.serial)) == 3


def test_a_rollout_must_make_sense(cloud, fleet):
    a, = fleet("ROLL-G", 1)

    def status(**body):
        return cloud.maintainer("POST", "/rollouts", {"version": "1.1.0", "devices": [a.serial], **body})[0]
    assert status(devices=[]) == status(devices=[a.serial, a.serial]) == status(first=0) == status(devices=["a/b"]) == 422
    assert status(version="9.9.9") == status(version="1.3.0") == status(devices=[a.serial, "DEMO-0003"]) == 409
    assert status(devices=[a.serial, "NO-SUCH"]) == 404
    for who in (cloud.operator, cloud.releaser):
        assert who("POST", "/rollouts", {"version": "1.1.0", "devices": [a.serial]})[0] == 403
    assert not cloud.orders(a.serial)
