"""The web part's connections to the database: tried twice, and never more
than the connection."""

import logging

import psycopg
import pytest
from demo import address, web
from fastapi.testclient import TestClient


@pytest.fixture
def connects(monkeypatch, tmp_path):
    (tmp_path / "db-password").write_text("secret-of-the-test")
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    monkeypatch.setattr(web.time, "sleep", lambda _s: None)
    calls, answers = [], []

    def connect(**_kw):
        calls.append(1)
        answer = answers.pop(0) if answers else psycopg.OperationalError("nobody there")
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(web.psycopg, "connect", connect)
    monkeypatch.setattr(address.DATABASE, "now", lambda: "192.0.2.7")
    return calls, answers


def test_one_failed_connection_is_tried_again_and_logged(connects, caplog):
    calls, answers = connects
    answers += [psycopg.OperationalError("a passing fault"), "the connection"]
    with caplog.at_level(logging.WARNING):
        assert web.connect() == "the connection"
    assert len(calls) == 2 and "a passing fault" in caplog.text and "secret-of-the-test" not in caplog.text


def test_a_database_that_is_down_is_a_503(connects):
    calls, _ = connects
    r = TestClient(web.app()).get("/api/v1/devices")
    assert (r.status_code, r.json()) == (503, {"error": "The database doesn't answer"})
    assert len(calls) == 2


def test_a_query_that_fails_is_not_repeated(connects):
    calls, answers = connects

    class Breaks:
        queries = 0

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def execute(self, *_):
            Breaks.queries += 1
            raise psycopg.OperationalError("the server closed the connection")
    answers.append(Breaks())
    assert TestClient(web.app()).get("/api/v1/devices").status_code == 503
    assert (len(calls), Breaks.queries) == (1, 1)
