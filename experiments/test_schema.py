"""docs/data-model.md, section 5: what the database itself refuses."""
import os

import psycopg
import pytest
from psycopg import errors

DSN = os.environ["ADMIN_DSN"]


@pytest.fixture
def as_role():
    with psycopg.connect(DSN) as c:     # rolled back at the end
        c.execute("INSERT INTO platform.operator VALUES ('olli', 'x', true, false, false), "
                  "('rita', 'x', false, true, false), ('mia', 'x', false, false, true)")
        c.execute("INSERT INTO platform.device (serial, expected) VALUES ('SN-9', true)")

        def run(role, sql, *args):
            with c.transaction():
                c.execute(f"SET LOCAL ROLE {role}")
                cur = c.execute(sql, args)
                rows = cur.fetchall() if cur.description else cur.rowcount
                c.execute("RESET ROLE")
                return rows
        yield run
        c.rollback()


ASK = "INSERT INTO platform.request (kind, serial, requested_by) VALUES (%s, 'SN-9', %s)"


@pytest.mark.parametrize("kind", ["release", "block", "unblock"])
def test_only_a_releaser_may_ask_for_these(as_role, kind):
    with pytest.raises(errors.InsufficientPrivilege):
        as_role("demo_web", ASK, kind, "olli")
    assert as_role("demo_web", ASK, kind, "rita") == 1


@pytest.mark.parametrize("kind", ["hold", "configure", "resolve"])
def test_only_one_who_operates_may_ask_for_these(as_role, kind):
    with pytest.raises(errors.InsufficientPrivilege):
        as_role("demo_web", ASK, kind, "rita")
    assert as_role("demo_web", ASK, kind, "olli") == 1


def test_only_one_who_operates_may_send_a_command(as_role):
    sql = "INSERT INTO platform.command (serial, body, created_by, expires_at) VALUES ('SN-9', '{}', %s, now() + '1 min')"
    with pytest.raises(errors.InsufficientPrivilege):
        as_role("demo_web", sql, "rita")
    assert as_role("demo_web", sql, "olli") == 1


@pytest.mark.parametrize("role, sql", [
    ("demo_web", "UPDATE platform.device SET access = 'released'"),
    ("demo_web", "INSERT INTO platform.request (kind, serial, requested_by, state) VALUES ('hold', 'SN-9', 'olli', 'done')"),
    ("demo_web", "UPDATE platform.operator SET can_release = true"),
    ("demo_web", "INSERT INTO telemetry.reading VALUES ('SN-9', now(), 'x', 1)"),
    ("demo_web", "SELECT * FROM broker.rules('backend', 'worker')"),
    ("demo_web", "UPDATE platform.audit SET actor = 'x'"),
    ("demo_worker", "UPDATE platform.audit SET actor = 'x'"),
    ("demo_worker", "DELETE FROM platform.audit"),
    ("demo_worker", "INSERT INTO platform.request (kind, serial, requested_by) VALUES ('release', 'SN-9', 'rita')"),
    ("demo_worker", "SELECT password_hash FROM platform.operator"),
    ("demo_worker", "SELECT * FROM platform.session"),
    ("demo_emqx", "SELECT * FROM platform.device"),
    ("demo_emqx", "SELECT * FROM telemetry.reading"),
    ("demo_web", "INSERT INTO platform.release (version, model, counter) VALUES ('1.1.0', 'm', 0)"),
    ("demo_web", "SELECT content FROM platform.release_file"),
    ("demo_worker", "INSERT INTO platform.release (version, model, counter) VALUES ('1.1.0', 'm', 0)"),
    ("demo_worker", "UPDATE platform.release_file SET content = ''"),
    ("demo_publisher", "UPDATE platform.release SET counter = 0"),
    ("demo_publisher", "DELETE FROM platform.release_file"),
    ("demo_publisher", "SELECT * FROM platform.device"),
    ("demo_publisher", "INSERT INTO platform.audit (actor, action) VALUES ('x', 'y')"),
])
def test_not_permitted(as_role, role, sql):
    with pytest.raises(errors.InsufficientPrivilege):
        as_role(role, sql)


def test_what_each_needs_is_permitted(as_role):
    assert as_role("demo_worker", "UPDATE platform.device SET access = 'released' WHERE serial = 'SN-9'") == 1
    assert len(as_role("demo_emqx", "SELECT * FROM broker.rules('devices', 'SN-9')")) == 2
    assert len(as_role("demo_emqx", "SELECT * FROM broker.rules('devices', 'never-seen')")) == 4
    assert as_role("demo_web", "SELECT password_hash FROM platform.operator WHERE name = 'olli'") == [("x",)]
    assert as_role("demo_worker", "SELECT name, can_release FROM platform.operator WHERE name = 'rita'") == [("rita", True)]


@pytest.mark.parametrize("name", ["#", "+", "a/b", "", "a b", "x" * 65, "worker'--", ".x", "SN-1\n"])
def test_a_name_that_is_no_serial_number_opens_nothing(as_role, name):
    assert as_role("demo_emqx", "SELECT * FROM broker.rules('devices', %s)", name) == []
    with pytest.raises(errors.CheckViolation):
        as_role("demo_worker", "INSERT INTO platform.device (serial, expected) VALUES (%s, false)", name)


def test_one_open_alarm_of_a_kind(as_role):
    sql = "INSERT INTO platform.alarm (serial, kind, detail) VALUES ('SN-9', 'clone', '')"
    as_role("demo_worker", sql)
    with pytest.raises(errors.UniqueViolation):
        as_role("demo_worker", sql)


def test_a_release_is_added_whole_and_is_in_the_audit(as_role):
    add = "INSERT INTO platform.release (version, model, counter) VALUES (%s, 'm', 0)"
    file = "INSERT INTO platform.release_file (version, place, content, sha256) VALUES ('1.1.0', 'A', 'abc', {})"
    as_role("demo_publisher", add, "1.1.0")
    with pytest.raises(errors.CheckViolation):
        as_role("demo_publisher", file.format("sha256('abd')"))
    assert as_role("demo_publisher", file.format("sha256('abc')")) == 1
    assert as_role("demo_web", "SELECT actor, detail->>'version' FROM platform.audit WHERE action = 'release_added'") \
        == [("publisher", "1.1.0")]
    for wrong in ("1.1", "1.01.0", "1.1.0\n", "../1.1.0", "1.1.0/A"):
        with pytest.raises(errors.CheckViolation):
            as_role("demo_publisher", add, wrong)


RESTART = ("INSERT INTO platform.maintenance_order (kind, serial, created_by, expires_at) "
           "VALUES ('restart', 'SN-9', %s, now() + '1 min')")
UPDATE = ("INSERT INTO platform.maintenance_order (kind, serial, version, no_way_back, created_by, expires_at) "
          "VALUES ('update', 'SN-9', %s, %s, 'mia', now() + '1 min')")


@pytest.mark.parametrize("role", ["demo_web", "demo_worker"])
def test_only_one_who_maintains_may_order(as_role, role):
    for who in ("olli", "rita", "nobody"):
        with pytest.raises(errors.InsufficientPrivilege):
            as_role(role, RESTART, who)
    assert as_role(role, RESTART, "mia") == 1
    with pytest.raises(errors.UniqueViolation):     # one order at a time
        as_role(role, RESTART, "mia")


def test_what_cant_be_undone_must_be_said(as_role):
    for version, counter in (("1.1.0", 0), ("1.2.0", 1), ("1.3.0", 1)):
        as_role("demo_publisher", "INSERT INTO platform.release (version, model, counter) VALUES (%s, 'm', %s)", version, counter)
    for version in ("1.2.0", "1.3.0"):      # from the factory's version, both shut it out
        with pytest.raises(errors.CheckViolation):
            as_role("demo_web", UPDATE, version, False)
    assert as_role("demo_web", UPDATE, "1.2.0", True) == 1
    as_role("demo_worker", "UPDATE platform.maintenance_order SET state = 'installed', finished_at = now()")
    as_role("demo_worker", "WITH r AS (INSERT INTO platform.registration (serial, req, body, answer) VALUES ('SN-9', 'r', "
            "'{\"app\": {\"version\": \"1.2.0\"}}', 'hold') RETURNING id) "
            "UPDATE platform.device SET registration = (SELECT id FROM r) WHERE serial = 'SN-9'")
    assert as_role("demo_web", UPDATE, "1.3.0", False) == 1     # from 1.2.0 it takes nothing more away
