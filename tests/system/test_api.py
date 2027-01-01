"""The API's own rules. Every answer in every test is checked against
api/openapi.yaml too: conftest.py."""

import urllib.request

from conftest import SPEC, Api

ONE = "/devices/DEMO-0003"


def test_nothing_without_a_session():
    nobody = Api()
    for path, operations in SPEC["paths"].items():
        for method in operations.keys() - {"parameters"}:
            if path == "/health" or (path, method) == ("/session", "post"):
                continue
            url = path.replace("{serial}", "DEMO-0003").replace("{domain}", "telemetry").replace("{id}", "1")
            assert nobody(method.upper(), url)[0] == 401, (method, url)


def test_a_session_alone_isnt_enough_to_change_anything(cloud):
    """Another site's page can make the browser send the cookie, not the header."""
    for header in ({"X-CSRF-Token": ""}, {"X-CSRF-Token": "wrong"}):
        assert cloud.operator("POST", ONE + "/commands", {"do": "ping"}, header)[0] == 403


def test_each_operator_only_what_they_may(cloud):
    """ACC-6"""
    def access(who, action):
        return who("POST", ONE + "/access", {"action": action, "reason": "x"})[0]
    assert {access(cloud.operator, a) for a in ("release", "block", "unblock")} == {403}
    assert access(cloud.releaser, "hold") == 403
    assert cloud.releaser("POST", ONE + "/commands", {"do": "ping"})[0] == 403
    assert cloud.releaser("PUT", ONE + "/config/telemetry", {"schema": 1, "content": {}})[0] == 403
    for who in (cloud.operator, cloud.releaser):
        assert who("POST", ONE + "/orders", {"op": "restart"})[0] == 403
    assert {access(cloud.maintainer, a) for a in ("release", "hold", "block", "unblock")} == {403}
    assert cloud.maintainer("POST", ONE + "/commands", {"do": "ping"})[0] == 403


def test_bad_input_is_refused(cloud):
    o = cloud.operator
    assert o("POST", ONE + "/commands", {"do": "a b"})[0] == 422
    assert o("POST", ONE + "/commands", {"do": "ping", "expires_in_s": 0})[0] == 422
    assert o("POST", ONE + "/commands", {"do": "ping", "surprise": 1})[0] == 422
    assert o("POST", ONE + "/access", {"action": "hold", "reason": ""})[0] == 422
    assert o("POST", ONE + "/config/telemetry/resolve", {"how": "replace", "reported": [0, 0]})[0] == 422
    m = cloud.maintainer
    assert m("POST", ONE + "/orders", {"op": "update"})[0] == 422
    assert m("POST", "/rollouts", {"version": "../1.1.0", "devices": ["DEMO-0003"]})[0] == 422
    assert m("POST", "/devices/NO-SUCH/orders", {"op": "restart"})[0] == 404
    assert o("GET", "/devices/NO-SUCH")[0] == 404 and o("GET", "/requests/999999")[0] == 404
    assert o("POST", "/devices/NO-SUCH/commands", {"do": "ping"})[0] == 404


def test_what_was_done_is_in_the_audit(cloud):
    """OPS-2"""
    cloud.db.execute("INSERT INTO platform.device (serial, expected) VALUES ('T-AUDIT-1', true) ON CONFLICT DO NOTHING")
    cloud.change("T-AUDIT-1", "hold", "for the audit")
    a = cloud.operator("GET", "/audit?serial=T-AUDIT-1&limit=1")[1][0]
    assert (a["actor"], a["action"], a["detail"]["reason"]) == ("operator", "hold_done", "for the audit")


def test_the_pages_policy_allows_only_its_own_script():
    with urllib.request.urlopen("http://web:8080/") as r:
        policy = r.headers["Content-Security-Policy"]
        assert "script-src 'self'" in policy and "unsafe" not in policy
        assert b"Not for production" in r.read()
    with urllib.request.urlopen("http://web:8080/production.md") as r:
        assert b"Licences" in r.read()


def test_alarms_are_closed_by_somebody(cloud):
    cloud.db.execute("INSERT INTO platform.alarm (serial, kind, detail) VALUES ('T-ALARM-1', 'clone', 'x')")
    a = cloud.alarms("T-ALARM-1")["clone"]
    assert cloud.releaser("POST", f"/alarms/{a['id']}/close")[0] == 403
    assert cloud.operator("POST", f"/alarms/{a['id']}/close")[1]["closed_by"] == "operator"
    assert not cloud.alarms("T-ALARM-1")


def test_the_database_compiles_no_query(cloud):
    """It took most of a second for a query of a few milliseconds, which the page Firmware asks for every two seconds."""
    assert cloud.one("SHOW jit") == "off"
