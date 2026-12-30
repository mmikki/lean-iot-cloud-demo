"""What the site's program makes of the cloud's list, and of the broker's own messages."""

import dcbor
import pytest
from site_program import SERIAL, Seen, came_or_went, changes, rights, role, rules_of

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


@pytest.mark.parametrize("line, what", [
    ("1798654842: New client connected from 10.0.0.1:42963 as SN-1 (p5, c1, k60, u'SN-1').", ("SN-1", True)),
    ("1798654842: Client SN-1 closed its connection.", ("SN-1", False)),
    ("1798654842: Client SN-1 been disconnected by administrative action.", ("SN-1", False)),
    ("1798654842: Client SN-1 has exceeded timeout, disconnecting.", ("SN-1", False)),
    ("1798654842: Bad socket read/write on client SN-1: The connection was lost.", ("SN-1", False)),
    ("1798654842: Client SN-1 already connected, closing old connection.", None),
    ("1798654842: New connection from 10.0.0.1:42963 on port 8883.", None),
    # The forwarder and the program itself, and a name that no certificate should have.
    ("1798654842: New client connected from /run/site/mqtt.sock as _forwarder-1f (p5, c0, k60, u'_forwarder-1f').", None),
    ("1798654842: New client connected from 10.0.0.1:42963 as SN-1 (p5, c1, k60, u'SN-2').", None),
    ("1798654842: Client _program-1f disconnected.", None)])
def test_who_comes_and_goes(line, what):
    assert came_or_went(line) == what


def test_no_device_has_a_name_as_our_own():
    assert not SERIAL.fullmatch("_program-1f")


@pytest.fixture
def seen(tmp_path):
    now = [1_000_000.0]
    s = Seen(tmp_path / "seen.json", lambda: now[0])
    s.now = now
    return s


def test_the_state_is_as_the_contract_has_it(seen):
    seen.note("A", True, True)
    seen.note("X", True, False)
    seen.now[0] += 100
    seen.note("X", False, False)
    seen.note("X", True, False)
    seen.now[0] += 5
    s = seen.state(the_list(A={}), {"A": False})
    check("site/state", {**s, "list": s["list"].hex()})
    assert s["devices"] == {"connected": 1, "refused": [{"serial": "X", "since_s": 105, "last_s": 5}]}
    check("site/state", seen.state(None, {}))
    # On the list now: it isn't at the door any more. And all of it is still known after a new start.
    seen.listed(["A", "X"])
    again = Seen(seen.file, seen.clock)
    assert again.state(None, {"A": False, "X": False})["devices"] == {"connected": 2}


def test_the_newest_at_the_door_are_named_and_the_others_counted(seen):
    for n in range(40):
        seen.now[0] += 1
        seen.note(f"X-{n}", True, False)
    s = seen.state(None, {})
    check("site/state", s)
    assert [d["serial"] for d in s["devices"]["refused"]][:2] == ["X-39", "X-38"] and s["devices"]["refused_more"] == 8
    seen.now[0] += 86400
    seen.note("X-1", True, False)
    assert seen.state(None, {})["devices"] == {"connected": 0, "refused": [{"serial": "X-1", "since_s": 86438, "last_s": 0}]}


def test_what_is_kept_can_be_broken(tmp_path):
    (tmp_path / "seen.json").write_text("{")
    assert Seen(tmp_path / "seen.json").here == set()
