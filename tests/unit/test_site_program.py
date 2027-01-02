"""What the site's program makes of the cloud's list, and of what the broker's log says."""

import json

import dcbor
import pytest
from site_broker import Report
from site_program import SERIAL, Seen, changes, rights, role, rules_of

from demo.contract import Invalid, check


def the_list(**devices):
    return dcbor.encode({"site": "site-1", "gateways": {"GW-1": {}}, "devices": devices})


def commands(old, new):
    return [[c["command"] for c in device] for device in changes(old, new)]


def test_the_list_gives_the_rights():
    assert rights(the_list(A={}, B={"released": True})) == {"A": False, "B": True}
    assert rights(the_list()) == {}


@pytest.mark.parametrize("content", [b"", b"\xa0", b"\xff\x00", the_list(A={"released": False}), the_list(**{"A/#": {}}),
                                     the_list(A={}) + b"\0", dcbor.encode({"devices": {"A": {}}})])
def test_what_isnt_a_list_changes_nothing(content):
    with pytest.raises(Invalid):
        rights(content)


def test_a_device_gets_its_own_topics_only():
    for released in (False, True):
        topics = [a["topic"] for a in role("SN-1", released)["acls"]]
        assert all(t.split("/")[:2] in (["d2c", "SN-1"], ["c2d", "SN-1"]) for t in topics)
    send = [a["topic"] for a in role("SN-1", False)["acls"] if a["acltype"] == "publishClientSend"]
    assert send == ["d2c/SN-1/register", "d2c/SN-1/cfg/#", "d2c/SN-1/health", "d2c/SN-1/fw/get"]


def test_what_the_broker_has_is_read_back_as_it_was_given():
    ours = {"rolename": "program", "acls": [{"acltype": "publishClientSend", "topic": "d2c/site/state"}]}
    assert rules_of([ours, role("A", True), role("B", False)]) == {"A": True, "B": False}


def test_only_a_release_leaves_the_connection_alone():
    assert commands({"A": False}, {"A": True}) == [["modifyRole"]]
    assert commands({"A": True}, {"A": False}) == [["modifyRole", "modifyClient"]]
    assert commands({}, {"A": False}) == commands({}, {"A": True}) == [["createRole", "createClient"]]
    assert commands({"A": True}, {}) == [["deleteClient", "deleteRole"]]
    assert commands({"A": True, "B": False}, {"A": True, "B": False}) == []


def test_those_who_lose_a_right_come_first():
    todo = changes({"A": False, "B": True, "C": True}, {"A": True, "B": False})
    order = [c[0].get("username", c[0].get("rolename")) for c in todo]
    assert order == ["C", "d:B", "d:A"]


def test_no_device_has_a_name_as_our_own():
    assert not SERIAL.fullmatch("_program-1f")


class At:
    """The program's memory, with a clock that the test moves, and what the broker's log says."""

    def __init__(self, folder):
        self.now, self.file = 1_000_000.0, folder / "seen.json"
        self.report = Report(lambda: self.now)
        self.starts()

    def starts(self):
        self.seen = Seen(self.file, lambda: self.now)

    def hears(self, listed=(), came=(), went=(), denied=()):
        for s in came:
            assert self.report.line(f"1: New client connected from 10.0.0.1:4 as {s} (p5, c1, k60, u'{s}').")
        for s in went:
            assert self.report.line(f"1: Client {s} closed its connection.")
        for s in denied:
            assert self.report.line(f"1: Denied PUBLISH from {s} (d0, q1, r0, m1, 'x', ... (2 bytes))")
        return self.seen.hear(json.loads(json.dumps({"came": self.report.came, "denied": self.report.denied})), listed)

    def says(self, listed=()):
        s = self.seen.state(None, listed)
        check("site/state", s)
        return s["devices"]


@pytest.fixture
def at(tmp_path):
    return At(tmp_path)


def test_the_state_is_as_the_contract_has_it(at):
    assert at.hears("A", came="AX")
    at.now += 100
    assert at.hears("A", went="X") and at.hears("A", came="X") and not at.hears("A")
    at.now += 5
    assert at.says("A") == {"connected": 1, "refused": [{"serial": "X", "since_s": 105, "last_s": 5}], "denied": {"count": 0}}
    s = at.seen.state(the_list(A={}), {"A": False})
    check("site/state", {**s, "list": s["list"].hex()})
    # On the list now: it isn't at the door any more. And all of it is still known after a new start.
    at.seen.listed("AX")
    at.starts()
    assert at.says("AX") == {"connected": 2}


def test_the_newest_at_the_door_are_named_and_the_others_counted(at):
    for n in range(40):
        at.now += 1
        at.hears(came=[f"X-{n}"])
    s = at.says()
    assert [d["serial"] for d in s["refused"]][:2] == ["X-39", "X-38"] and s["refused_more"] == 8
    at.now += 86400
    at.hears(came=["X-1"])
    assert at.says()["refused"] == [{"serial": "X-1", "since_s": 86438, "last_s": 0}]


def test_one_that_is_taken_off_the_list_is_at_the_door_only_once_it_comes_again(at):
    at.hears("A", came="A")
    assert at.hears("", went="A") and "refused" not in at.says()
    at.now += 1
    assert at.hears("", came="A") and at.says()["refused"][0]["serial"] == "A"


def test_who_isnt_there_is_named_after_five_minutes(at):
    """Those that never came first, and then the one that has been away longest."""
    listed = ["A", "B", "C", "NEVER"]
    at.hears(listed, came="ABC")
    at.now += 60
    assert at.hears(listed, went="B")
    at.now += 60
    at.hears(listed, went="A")
    at.now += 179
    assert "away" not in at.says(listed)
    at.now += 1
    assert at.says(listed)["away"] == [{"serial": "NEVER"}]
    at.now += 120
    assert at.says(listed)["away"] == [{"serial": "NEVER"}, {"serial": "B", "last_s": 360}, {"serial": "A", "last_s": 300}]
    # Both know it after a new start of the program. One comes back, and one is no device of the site any more.
    at.starts()
    at.hears(["A", "B", "C"], came="B")
    assert at.says(listed)["away"] == [{"serial": "A", "last_s": 300}]


def test_a_new_start_of_the_broker_or_the_program_makes_nobody_look_gone(at):
    at.hears("AB", came="AB")
    at.now += 1000
    at.report = Report(lambda: at.now)          # the broker's log begins anew, and so does the program
    at.starts()
    assert at.hears("AB") and at.says("AB")["connected"] == 0
    at.now += 10
    at.hears("AB", came="A")
    at.now += 290
    assert at.says("AB") == {"connected": 1, "away": [{"serial": "B", "last_s": 300}], "denied": {"count": 0}}
    # What came and went while the program was down, it learns from the log all the same.
    at.report.line("1: Client A closed its connection.")
    at.report.line("1: New client connected from 10.0.0.1:4 as B (p5, c1, k60, u'B').")
    at.now += 400
    at.starts()
    at.hears("AB")
    assert at.says("AB") == {"connected": 1, "away": [{"serial": "A", "last_s": 400}], "denied": {"count": 0}}


def test_forty_that_never_came(at):
    listed = [f"N-{n}" for n in range(40)]
    at.hears(listed)
    at.now += 300
    s = at.says(listed)
    assert len(s["away"]) == 32 and s["away_more"] == 8


def test_refused_messages_of_the_sites_devices_are_counted_since_the_program_started(at):
    assert "denied" not in at.says("AB")        # nothing heard yet: that isn't the same as none
    at.hears("AB", denied="A")                  # from before it started
    assert at.says("AB")["denied"] == {"count": 0}
    assert at.hears("AB", denied="AXA")
    assert at.says("AB")["denied"] == {"count": 2, "last": ["A"]}
    assert not at.hears("AB", denied="A")       # the cloud knows of it already: with the next state is soon enough
    assert at.hears("AB", denied="B")
    assert at.says("AB")["denied"] == {"count": 4, "last": ["B", "A"]}
    listed = [f"D-{n}" for n in range(10)]
    at.hears(listed, denied=listed)
    assert at.says(listed)["denied"] == {"count": 14, "last": [f"D-{n}" for n in range(9, 1, -1)]}


def test_what_a_device_sends_before_the_broker_has_its_rule_is_no_fault(at):
    """After a power cut the devices can be back before the site's program has given the broker its list."""
    at.hears("AB")
    at.now += 100
    at.report.line("1: Denied PUBLISH from A (d0, q1, r0, m1, 'x', ... (2 bytes))")
    at.now += 0.3
    at.seen.given = {"A": at.now}
    at.now += 0.5
    assert not at.hears("AB", denied="A") and at.says("AB")["denied"] == {"count": 0}
    at.now += 1
    assert at.hears("AB", denied="A") and at.says("AB")["denied"] == {"count": 1, "last": ["A"]}


@pytest.mark.parametrize("content", ["{", "{}", '{"here": ["A"], "door": {}}'])
def test_what_is_kept_can_be_broken_or_older(tmp_path, content):
    (tmp_path / "seen.json").write_text(content)
    assert Seen(tmp_path / "seen.json").here == set()
