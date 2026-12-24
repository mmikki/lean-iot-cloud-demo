"""With the database stopped: test.sh stops it first."""

from conftest import Api


def test_the_api_says_so():
    status, body = Api()("GET", "/devices")
    assert (status, body) == (503, {"error": "The database doesn't answer"})
    assert Api()("GET", "/health") == (503, {"ok": False, "database": False, "broker": False, "worker": False})
