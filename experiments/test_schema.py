"""docs/data-model.md, section 5: what the database itself refuses."""
import os
import threading
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from psycopg import errors
from psycopg.types.json import Jsonb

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


@pytest.mark.parametrize("kind", ["release", "block", "unblock", "move"])
def test_only_a_releaser_may_ask_for_these(as_role, kind):
    with pytest.raises(errors.InsufficientPrivilege):
        as_role("demo_web", ASK, kind, "olli")
    assert as_role("demo_web", ASK, kind, "rita") == 1


@pytest.mark.parametrize("kind", ["hold", "configure", "resolve", "readings", "live"])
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
    ("demo_web", "UPDATE platform.device SET site = NULL"),
    ("demo_web", "INSERT INTO platform.site VALUES ('site-9')"),
    ("demo_worker", "INSERT INTO platform.site VALUES ('site-9')"),
    ("demo_web", "INSERT INTO platform.request (kind, serial, requested_by, state) VALUES ('hold', 'SN-9', 'olli', 'done')"),
    ("demo_web", "UPDATE platform.operator SET can_release = true"),
    ("demo_web", "INSERT INTO telemetry.reading (serial, received_at, at, name, value) VALUES ('SN-9', now(), now(), 'x', 1)"),
    ("demo_web", "DELETE FROM telemetry.site_reading"),
    ("demo_worker", "UPDATE telemetry.site_reading SET apart = NULL, topic = NULL"),
    ("demo_web", "UPDATE platform.site SET by_store = false"),
    ("demo_worker", "INSERT INTO platform.site VALUES ('x')"),
    ("demo_web", "UPDATE platform.device_time SET released = true"),
    ("demo_worker", "UPDATE platform.device_time SET released = true"),
    ("demo_web", "SELECT * FROM broker.rules('backend', 'worker')"),
    ("demo_web", "UPDATE platform.audit SET actor = 'x'"),
    ("demo_worker", "UPDATE platform.audit SET actor = 'x'"),
    ("demo_worker", "DELETE FROM platform.audit"),
    ("demo_worker", "INSERT INTO platform.request (kind, serial, requested_by) VALUES ('release', 'SN-9', 'rita')"),
    ("demo_worker", "SELECT password_hash FROM platform.operator"),
    ("demo_worker", "SELECT * FROM platform.session"),
    ("demo_emqx", "SELECT * FROM platform.device"),
    ("demo_emqx", "SELECT * FROM telemetry.reading"),
    ("demo_web", "INSERT INTO platform.release (version, counter) VALUES ('1.1.0', 0)"),
    ("demo_web", "SELECT content FROM platform.release_file"),
    ("demo_worker", "INSERT INTO platform.release (version, counter) VALUES ('1.1.0', 0)"),
    ("demo_worker", "UPDATE platform.release_file SET content = ''"),
    ("demo_publisher", "UPDATE platform.release SET counter = 0"),
    ("demo_publisher", "DELETE FROM platform.release_file"),
    ("demo_publisher", "SELECT * FROM platform.device"),
    ("demo_publisher", "UPDATE platform.ca SET name = 'x'"),
    ("demo_publisher", "DELETE FROM platform.ca"),
    ("demo_publisher", "DELETE FROM platform.firmware_ca"),
    ("demo_web", "UPDATE platform.ca SET stolen_at = now()"),
    ("demo_worker", "INSERT INTO platform.firmware_ca (model, version, ca) VALUES ('m', '1.1.0', '')"),
    ("demo_publisher", "INSERT INTO platform.audit (actor, action) VALUES ('x', 'y')"),
    ("demo_web", "UPDATE platform.sending_limit SET by_operator = 1000"),
    ("demo_worker", "UPDATE platform.sending_limit SET to_device = NULL"),
    ("demo_web", "DELETE FROM platform.sending_limit"),
    ("demo_web", "INSERT INTO platform.request (kind, serial, requested_by, counts) VALUES ('configure', 'SN-9', 'olli', false)"),
    ("demo_web", "INSERT INTO platform.alarm (serial, kind, detail) VALUES ('*olli', 'operator_limit', '')"),
    ("demo_web", "INSERT INTO platform.command (serial, body, created_by, created_at, expires_at) "
                 "VALUES ('SN-9', '{}', 'olli', now() - interval '1 day', now())"),
])
def test_not_permitted(as_role, role, sql):
    with pytest.raises(errors.InsufficientPrivilege):
        as_role(role, sql)


def test_what_each_needs_is_permitted(as_role):
    assert as_role("demo_worker", "UPDATE platform.device SET access = 'released' WHERE serial = 'SN-9'") == 1
    assert len(as_role("demo_emqx", "SELECT * FROM broker.rules('devices', 'SN-9')")) == 2
    assert len(as_role("demo_emqx", "SELECT * FROM broker.rules('devices', 'never-seen')")) == 5
    assert as_role("demo_web", "SELECT password_hash FROM platform.operator WHERE name = 'olli'") == [("x",)]
    assert as_role("demo_worker", "SELECT name, can_release FROM platform.operator WHERE name = 'rita'") == [("rita", True)]


@pytest.mark.parametrize("name", ["#", "+", "a/b", "", "a b", "x" * 65, "worker'--", ".x", "SN-1\n"])
def test_a_name_that_is_no_serial_number_opens_nothing(as_role, name):
    assert as_role("demo_emqx", "SELECT * FROM broker.rules('devices', %s)", name) == []
    with pytest.raises(errors.CheckViolation):
        as_role("demo_worker", "INSERT INTO platform.device (serial, expected) VALUES (%s, false)", name)


def test_what_a_site_can_have(as_role):
    as_role("postgres", "INSERT INTO platform.site VALUES ('site-9')")
    with pytest.raises(errors.CheckViolation):      # a gateway of nothing
        as_role("demo_worker", "UPDATE platform.device SET gateway = true WHERE serial = 'SN-9'")
    assert as_role("demo_worker", "UPDATE platform.device SET gateway = true, site = 'site-9' WHERE serial = 'SN-9'") == 1
    with pytest.raises(errors.CheckViolation):      # the name of the site itself in its topics
        as_role("demo_worker", "INSERT INTO platform.device (serial, expected, site) VALUES ('site', true, 'site-9')")
    with pytest.raises(errors.ForeignKeyViolation):
        as_role("demo_worker", "UPDATE platform.device SET site = 'site-8' WHERE serial = 'SN-9'")


def test_one_open_alarm_of_a_kind(as_role):
    sql = "INSERT INTO platform.alarm (serial, kind, detail) VALUES ('SN-9', 'clone', '')"
    as_role("demo_worker", sql)
    with pytest.raises(errors.UniqueViolation):
        as_role("demo_worker", sql)


def test_a_stolen_ca_stays_stolen_and_is_in_the_audit(as_role):
    as_role("demo_publisher", "INSERT INTO platform.ca (sha256, name, serves) VALUES (sha256('1'), 'one', 'platform')")
    as_role("demo_publisher", "UPDATE platform.ca SET stolen_at = now()")
    for again in ("NULL", "now()"):
        with pytest.raises(errors.CheckViolation):
            as_role("demo_publisher", f"UPDATE platform.ca SET stolen_at = {again}")
    assert as_role("demo_web", "SELECT actor, detail->>'name' FROM platform.audit WHERE action = 'ca_stolen'") \
        == [("publisher", "one")]


def registered(as_role, serial, model, version, result):
    body = {"platform": {"model": model}, "app": {"version": version} | ({"update": {"result": result}} if result else {})}
    as_role("demo_worker", "WITH r AS (INSERT INTO platform.registration (serial, req, body, answer) "
            "VALUES (%s, 'r', %s, 'hold') RETURNING id) UPDATE platform.device SET registration = r.id FROM r WHERE serial = %s",
            serial, Jsonb(body), serial)


def test_who_trusts_a_ca_is_known_only_for_a_confirmed_version_of_ours(as_role):
    """A device on trial can still go back to its old version, and whom that trusts."""
    for ca in "12":
        as_role("demo_publisher", f"INSERT INTO platform.ca (sha256, name, serves) VALUES (sha256('{ca}'), '{ca}', 'platform')")
    for version, ca in (("1.0.0", 1), ("1.1.0", 2)):
        as_role("demo_publisher", "INSERT INTO platform.firmware_ca (model, version, ca) "
                f"VALUES ('m', '{version}', sha256('{ca}'))")
    says = {"T-OLD": ("m", "1.0.0", None), "T-NEW": ("m", "1.1.0", "installed"), "T-TRIAL": ("m", "1.1.0", "trial"),
            "T-BACK": ("m", "1.0.0", "went_back"), "T-OTHER": ("x", "1.1.0", None), "T-SILENT": None}
    for serial, body in says.items():
        as_role("demo_worker", "INSERT INTO platform.device (serial, expected) VALUES (%s, true)", serial)
        if body:
            registered(as_role, serial, *body)
    got = dict(as_role("demo_web", "SELECT serial::text, trusts FROM platform.device_ca "
                       "WHERE sha256 = sha256('1') AND serial LIKE 'T-%%'"))
    assert got == {"T-OLD": "yes", "T-BACK": "yes", "T-NEW": "no", "T-TRIAL": "unknown",
                   "T-OTHER": "unknown", "T-SILENT": "unknown"}


def test_a_release_is_added_whole_and_is_in_the_audit(as_role):
    add = "INSERT INTO platform.release (version, counter) VALUES (%s, 0)"
    file = "INSERT INTO platform.release_file (version, model, place, content, sha256) VALUES ('1.1.0', 'm', 'A', 'abc', {})"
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
ROLLOUT = ("INSERT INTO platform.rollout (version, no_way_back, first, at_once, order_lasts, created_by, run_by) "
           "VALUES (%s, %s, 1, 1, '1 min', %s, %s)")
UPDATE = ("INSERT INTO platform.maintenance_order (kind, serial, version, no_way_back, created_by, expires_at, rollout) "
          "SELECT 'update', 'SN-9', version, no_way_back, created_by, now() + '1 min', id "
          "FROM platform.rollout WHERE version = %s")


@pytest.mark.parametrize("role", ["demo_web", "demo_worker"])
def test_only_one_who_maintains_may_order(as_role, role):
    for who in ("olli", "rita", "nobody"):
        with pytest.raises(errors.InsufficientPrivilege):
            as_role(role, RESTART, who)
    assert as_role(role, RESTART, "mia") == 1
    with pytest.raises(errors.UniqueViolation):     # one order at a time
        as_role(role, RESTART, "mia")


def test_only_one_who_maintains_may_start_or_continue_a_rollout(as_role):
    as_role("demo_publisher", "INSERT INTO platform.release (version, counter) VALUES ('1.1.0', 0)")
    for who in ("olli", "rita"):
        with pytest.raises(errors.InsufficientPrivilege):
            as_role("demo_web", ROLLOUT, "1.1.0", False, who, who)
    with pytest.raises(errors.CheckViolation):      # not in another's name
        as_role("demo_web", ROLLOUT, "1.1.0", False, "mia", "olli")
    as_role("demo_web", ROLLOUT, "1.1.0", False, "mia", "mia")
    decide = ("INSERT INTO platform.rollout_decision (rollout, decision, decided_by) "
              "SELECT id, 'continue', %s FROM platform.rollout")
    with pytest.raises(errors.InsufficientPrivilege):
        as_role("demo_web", decide, "olli")
    assert as_role("demo_web", decide, "mia") == 1


def test_who_continues_a_rollout_from_its_beginning_runs_it(as_role):
    """The one way to run another's rollout that hasn't got past its first devices."""
    as_role("demo_publisher", "INSERT INTO platform.release (version, counter) VALUES ('1.1.0', 0)")
    as_role("demo_web", ROLLOUT, "1.1.0", False, "mia", "mia")
    with pytest.raises(errors.CheckViolation):
        as_role("demo_worker", "UPDATE platform.rollout SET run_by = 'olli'")
    assert as_role("demo_worker", "UPDATE platform.rollout SET run_by = 'olli', continued_at = now()") == 1
    for column in ("continued_at", "watched_from", "rest_from"):        # the worker's alone
        with pytest.raises(errors.InsufficientPrivilege):
            as_role("demo_web", "INSERT INTO platform.rollout (version, first, at_once, order_lasts, created_by, run_by, "
                    f"{column}) VALUES ('1.1.0', 1, 1, '1 min', 'mia', 'mia', now())")


def test_the_web_part_can_order_no_update_but_by_a_rollout(as_role):
    as_role("demo_publisher", "INSERT INTO platform.release (version, counter) VALUES ('1.1.0', 0)")
    as_role("demo_web", ROLLOUT, "1.1.0", False, "mia", "mia")
    for sql, args in ((UPDATE, ("1.1.0",)), ("UPDATE platform.rollout SET state = 'rest'", ())):
        with pytest.raises(errors.InsufficientPrivilege):
            as_role("demo_web", sql, *args)
    with pytest.raises(errors.CheckViolation):
        as_role("demo_web", RESTART.replace("'restart'", "'update'"), "mia")
    assert as_role("demo_worker", UPDATE, "1.1.0") == 1


def test_what_cant_be_undone_must_be_said(as_role):
    as_role("postgres", "UPDATE platform.sending_limit SET by_operator = 4 WHERE what = 'rollout'")
    for version, counter, said in (("1.1.0", 0, False), ("1.2.0", 1, True), ("1.3.0", 1, False), ("1.4.0", 1, False)):
        as_role("demo_publisher", "INSERT INTO platform.release (version, counter) VALUES (%s, %s)",
                version, counter)
        as_role("demo_web", ROLLOUT, version, said, "mia", "mia")
    with pytest.raises(errors.CheckViolation):      # from the factory's version it shuts out too
        as_role("demo_worker", UPDATE, "1.3.0")
    assert as_role("demo_worker", UPDATE, "1.2.0") == 1
    as_role("demo_worker", "UPDATE platform.maintenance_order SET state = 'installed', finished_at = now()")
    as_role("demo_worker", "WITH r AS (INSERT INTO platform.registration (serial, req, body, answer) VALUES ('SN-9', 'r', "
            "'{\"app\": {\"version\": \"1.2.0\"}}', 'hold') RETURNING id) "
            "UPDATE platform.device SET registration = (SELECT id FROM r) WHERE serial = 'SN-9'")
    assert as_role("demo_worker", UPDATE, "1.3.0") == 1     # from 1.2.0 it takes nothing more away


BATCH = "INSERT INTO platform.batch (action, reason, per_second, created_by) VALUES (%s, 'x', 5, %s)"


@pytest.mark.parametrize("action, may, mayn_t", [("hold", "olli", "rita"), ("release", "rita", "olli"),
                                                 ("block", "rita", "olli"), ("unblock", "rita", "mia")])
def test_a_batch_needs_the_same_rights_as_one_device(as_role, action, may, mayn_t):
    with pytest.raises(errors.InsufficientPrivilege):
        as_role("demo_web", BATCH, action, mayn_t)
    assert as_role("demo_web", BATCH, action, may) == 1


def test_who_ends_a_batch_and_which(as_role):
    end = "UPDATE platform.batch SET ended_by = %s WHERE action = %s"
    as_role("demo_web", BATCH, "release", "rita")
    as_role("demo_web", BATCH, "hold", "olli")
    with pytest.raises(errors.InsufficientPrivilege):
        as_role("demo_web", end, "olli", "release")
    with pytest.raises(errors.CheckViolation):
        as_role("demo_web", end, "olli", "hold")
    assert as_role("demo_web", end, "rita", "release") == 1


def test_the_web_part_cant_say_that_a_batch_is_done(as_role):
    for sql in ("UPDATE platform.batch SET state = 'done'", "UPDATE platform.batch_device SET state = 'done'"):
        with pytest.raises(errors.InsufficientPrivilege):
            as_role("demo_web", sql)
    with pytest.raises(errors.InsufficientPrivilege):
        as_role("demo_worker", BATCH, "release", "rita")


# --- How much may be sent down ----------------------------------------------------------------

PING, ON, OFF = '{"do": "ping"}', '{"do": "led", "on": true}', '{"do": "led", "on": false}'
SEND = ("INSERT INTO platform.command (serial, body, created_by, expires_at) "
        "SELECT %s, %s, %s, now() + interval '1 min' FROM generate_series(1, %s)")
TOO_MANY = errors.RaiseException


@pytest.fixture
def fleet(as_role):
    as_role("postgres", "INSERT INTO platform.device (serial, expected) SELECT 'F-' || n, true FROM generate_series(1, 40) n")
    as_role("postgres", "INSERT INTO platform.operator VALUES ('otto', 'x', true, false, true)")
    return [f"F-{n}" for n in range(1, 41)]


def test_one_device_gets_so_many_commands_from_all_operators(as_role, fleet):
    for who in ("olli", "otto"):
        assert as_role("demo_web", SEND, "SN-9", PING, who, 5) == 5
    for who in ("olli", "otto"):
        with pytest.raises(TOO_MANY, match='Too many: SN-9 gets at most 10 of "command" in 1 min. Wait'):
            as_role("demo_web", SEND, "SN-9", ON, who, 1)
    assert as_role("demo_web", SEND, fleet[0], PING, "olli", 1) == 1


def test_many_in_one_statement_are_counted_too(as_role):
    with pytest.raises(TOO_MANY):
        as_role("demo_web", SEND, "SN-9", PING, "olli", 11)
    assert as_role("demo_web", "SELECT count(*) FROM platform.command") == [(0,)]


@pytest.mark.parametrize("what, room", [
    # Whenever it was sent, the device may get it any moment.
    ("created_at = now() - interval '1 day'", False),
    ("created_at = now() - interval '1 day', state = 'sent', attempts = 9", False),
    # Over, and lately: the device may have got it just then.
    ("created_at = now() - interval '1 day', state = 'answered', answer = '{}', attempts = 1, "
     "answered_at = now() - interval '50 s'", False),
    ("created_at = now() - interval '1 day', state = 'expired', attempts = 1, expires_at = now() - interval '50 s'", False),
    ("state = 'answered', answer = '{}', attempts = 1, created_at = now() - interval '1 day', "
     "answered_at = now() - interval '61 s'", True),
    ("state = 'expired', attempts = 1, created_at = now() - interval '1 day', expires_at = now() - interval '61 s'", True),
    # It never got it.
    ("state = 'expired', created_at = now() - interval '1 day', expires_at = now()", True)])
def test_what_waits_for_a_device_counts_until_it_is_over(as_role, what, room):
    """Or a day's commands would all come at once, to a device that was away."""
    as_role("demo_web", SEND, "SN-9", PING, "olli", 10)
    as_role("postgres", f"UPDATE platform.command SET {what}")
    if room:
        assert as_role("demo_web", SEND, "SN-9", PING, "olli", 10) == 10
    with pytest.raises(TOO_MANY):
        as_role("demo_web", SEND, "SN-9", PING, "olli", 1)


def test_what_makes_a_device_safe_is_counted_apart(as_role):
    as_role("demo_web", SEND, "SN-9", ON, "olli", 10)
    for body in ('{"do": "led", "on": false, "x": 1}', '{"do": "led", "on": "false"}', '{"do": "valve", "on": false}'):
        with pytest.raises(TOO_MANY, match='"command"'):        # it only looks like it
            as_role("demo_web", SEND, "SN-9", body, "olli", 1)
    assert as_role("demo_web", SEND, "SN-9", OFF, "olli", 10) == 10
    with pytest.raises(TOO_MANY, match='"off"'):
        as_role("demo_web", SEND, "SN-9", OFF, "olli", 1)
    assert as_role("demo_web", ASK, "hold", "olli") == 1        # never limited


def test_an_operator_sends_so_many_to_all_devices(as_role, fleet):
    for serial in fleet[:6]:
        assert as_role("demo_web", SEND, serial, PING, "olli", 10) == 10
    with pytest.raises(TOO_MANY, match='Too many: olli may send at most 60 of "command" in 1 min. Wait'):
        as_role("demo_web", SEND, fleet[6], PING, "olli", 1)
    assert as_role("demo_web", SEND, fleet[6], PING, "otto", 1) == 1
    assert as_role("demo_web", SEND, fleet[6], OFF, "olli", 1) == 1
    as_role("postgres", "UPDATE platform.command SET created_at = created_at - interval '61 s'")
    assert as_role("demo_web", SEND, fleet[6], PING, "olli", 1) == 1


RESTART_OF = RESTART.replace("'SN-9'", "%s")
OVER = "UPDATE platform.maintenance_order SET state = 'done', sent_at = now(), finished_at = now() WHERE finished_at IS NULL"


def test_restarts_are_few(as_role, fleet):
    for _ in range(3):
        as_role("demo_web", RESTART, "mia")
        as_role("demo_worker", OVER)
    with pytest.raises(TOO_MANY, match='SN-9 gets at most 3 of "restart" in 3 hours'):
        as_role("demo_web", RESTART, "otto")
    for serial in fleet[:17]:
        as_role("demo_web", RESTART_OF, serial, "mia")
    with pytest.raises(TOO_MANY, match='mia may send at most 20 of "restart" in 1 hour'):
        as_role("demo_web", RESTART_OF, fleet[17], "mia")
    assert as_role("demo_web", RESTART_OF, fleet[17], "otto") == 1
    as_role("postgres", "UPDATE platform.maintenance_order SET created_at = created_at - interval '181 min', "
            "finished_at = finished_at - interval '181 min'")
    assert as_role("demo_web", RESTART, "mia") == 1


def test_an_order_that_was_never_sent_doesnt_count_for_the_device(as_role):
    for _ in range(5):
        as_role("demo_web", RESTART, "mia")
        as_role("demo_worker", "UPDATE platform.maintenance_order SET state = 'expired', finished_at = now() "
                "WHERE finished_at IS NULL")
    assert as_role("demo_web", RESTART, "mia") == 1


def test_updates_are_few(as_role):
    """A device's are counted for each order, as the worker may repeat one. An operator's for each rollout."""
    as_role("demo_publisher", "INSERT INTO platform.release (version, counter) VALUES ('1.1.0', 0)")
    as_role("demo_web", ROLLOUT, "1.1.0", False, "mia", "mia")
    for _ in range(3):
        assert as_role("demo_web", "SELECT platform.too_many_for('SN-9', 'update')") == [(None,)]
        as_role("demo_worker", UPDATE, "1.1.0")
        as_role("demo_worker", OVER.replace("done", "failed"))
    with pytest.raises(TOO_MANY, match='SN-9 gets at most 3 of "update" in 18 hours'):
        as_role("demo_worker", UPDATE, "1.1.0")
    assert "at most 3" in as_role("demo_web", "SELECT platform.too_many_for('SN-9', 'update')")[0][0]
    assert as_role("demo_web", RESTART, "mia") == 1         # another kind
    for _ in range(2):
        as_role("demo_web", ROLLOUT, "1.1.0", False, "mia", "mia")
    with pytest.raises(TOO_MANY, match='mia may send at most 3 of "rollout" in 1 hour'):
        as_role("demo_web", ROLLOUT, "1.1.0", False, "mia", "mia")


def test_without_a_number_nothing_is_sent(as_role):
    as_role("postgres", "DELETE FROM platform.sending_limit WHERE what IN ('command', 'change')")
    with pytest.raises(errors.NoDataFound):
        as_role("demo_web", SEND, "SN-9", PING, "olli", 1)
    with pytest.raises(errors.NoDataFound):
        change(as_role, 1)


CHANGE = ("INSERT INTO platform.request (kind, serial, args, requested_by) "
          "SELECT 'configure', %s, jsonb_build_object('domain', %s::text, 'content', jsonb_build_object('n', %s::int + n)), %s "
          "FROM generate_series(1, %s) n")
TO = "INSERT INTO platform.request (kind, serial, args, requested_by) VALUES (%s, 'SN-9', %s, 'olli')"
LATER = "UPDATE platform.request SET requested_at = requested_at - %s::interval"


def change(as_role, n, domain="telemetry", serial="SN-9", who="olli", first=0):
    return as_role("demo_web", CHANGE, serial, domain, first, who, n)


def to(as_role, content, kind="configure", **more):
    return as_role("demo_web", TO, kind, Jsonb({"domain": "telemetry", "content": content, **more}))


def test_a_domain_is_changed_15_times_and_then_each_10_minutes(as_role, fleet):
    """Below what the device takes: 20, and then the same (the client's CMD-4)."""
    assert change(as_role, 8) == 8 and change(as_role, 7, who="otto", first=8) == 7
    for who in ("olli", "otto"):
        with pytest.raises(TOO_MANY, match='SN-9 gets at most 15 changes of "telemetry" at once, and then one each 10 mins. '
                                           r'Wait 10 min, until \d\d:\d\d UTC'):
            change(as_role, 1, who=who, first=20)
    assert change(as_role, 1, domain="health") == 1 and change(as_role, 1, serial=fleet[0]) == 1
    as_role("postgres", LATER, "9 min")
    with pytest.raises(TOO_MANY, match="Wait 1 min"):
        change(as_role, 1, first=20)
    as_role("postgres", LATER, "1 min")
    assert change(as_role, 1, first=20) == 1
    with pytest.raises(TOO_MANY, match="Wait 10 min"):
        change(as_role, 1, first=21)
    as_role("postgres", LATER, "100 min")
    assert change(as_role, 10, first=30) == 10
    with pytest.raises(TOO_MANY):
        change(as_role, 1, first=40)
    as_role("postgres", LATER, "3 days")        # no more than 15 are saved
    with pytest.raises(TOO_MANY):
        change(as_role, 16, first=50)
    assert change(as_role, 15, first=50) == 15


def test_until_when_to_wait_is_a_time_to_try_again(as_role):
    change(as_role, 15)
    before = datetime.now(UTC)
    with pytest.raises(TOO_MANY) as e:
        change(as_role, 1, first=20)
    may_at = [(t + timedelta(minutes=11)).strftime("until %H:%M UTC") for t in (before - timedelta(seconds=5), datetime.now(UTC))]
    assert any(t in str(e.value) for t in may_at)       # the next whole minute


def test_a_domain_is_always_switched_off_in_place_of_the_next_change(as_role):
    """As in the device: the empty map is off."""
    change(as_role, 15)
    assert to(as_role, {}) == 1
    for looks_like_it in ({"enabled": False}, {"x": {}}, [], None):
        with pytest.raises(TOO_MANY, match="Wait 20 min"):
            to(as_role, looks_like_it)
    assert [to(as_role, {}) for _ in range(20)] == [1] * 20     # off already: nothing goes to the device
    as_role("postgres", LATER, "19 min")
    with pytest.raises(TOO_MANY, match="Wait 1 min"):
        to(as_role, {"enabled": True})
    as_role("postgres", LATER, "1 min")
    assert to(as_role, {"enabled": True}) == 1
    assert to(as_role, {}, kind="resolve", how="replace") == 1


def test_only_what_the_device_may_get_counts(as_role):
    for _ in range(20):
        to(as_role, {"a": 1, "b": 2})
        to(as_role, {"b": 2, "a": 1})               # the same
    change(as_role, 14)
    with pytest.raises(TOO_MANY):
        change(as_role, 1, first=20)
    as_role("demo_worker", "UPDATE platform.request SET state = 'failed' WHERE args->'content'->>'n' = '3'")
    assert change(as_role, 1, first=20) == 1        # the worker refused one: too large, for example


def test_what_the_worker_refused_is_new_when_it_is_asked_for_again(as_role):
    """The device gets it for the first time."""
    to(as_role, {"a": 1})
    as_role("demo_worker", "UPDATE platform.request SET state = 'failed'")
    to(as_role, {"a": 1})
    change(as_role, 14)
    with pytest.raises(TOO_MANY):
        change(as_role, 1, first=20)


def test_a_decision_is_a_change_too(as_role):
    """Also one that sends what was asked for last: the device has something else there."""
    to(as_role, {"a": 1})
    for _ in range(14):
        assert to(as_role, {"a": 1}, kind="resolve", how="replace") == 1
    with pytest.raises(TOO_MANY):
        as_role("demo_web", TO, "resolve", Jsonb({"domain": "telemetry", "how": "revert"}))
    for kind in ("hold", "configure"):              # another kind, and another domain
        assert as_role("demo_web", TO, kind, Jsonb({"domain": "mqtt", "reason": "r"})) == 1


# One operator, all devices

EACH = ("INSERT INTO platform.request (kind, serial, args, requested_by) SELECT 'configure', 'F-' || 1 + n %% 40, "
        "jsonb_build_object('domain', 'd' || n, 'content', %s::jsonb), %s FROM generate_series(%s::int, %s) n")


def each(as_role, first, last, who="olli", content='{"a": 1}'):
    """Another domain each time, so that no device has too many."""
    return as_role("demo_web", EACH, content, who, first, last)


def test_an_operator_changes_so_many_domains_of_all_devices(as_role, fleet):
    assert each(as_role, 1, 59) == 59
    assert as_role("demo_web", TO, "resolve", Jsonb({"domain": "telemetry", "how": "revert"})) == 1     # a decision is one too
    before = datetime.now(UTC)
    with pytest.raises(TOO_MANY, match="Too many: olli may send at most 60 changes in 10 mins. "
                                       r"Wait 10 min, until \d\d:\d\d UTC") as e:
        each(as_role, 61, 61)
    may_at = [(t + timedelta(minutes=11)).strftime("until %H:%M UTC") for t in (before - timedelta(seconds=5), datetime.now(UTC))]
    assert any(t in str(e.value) for t in may_at)
    assert each(as_role, 61, 61, who="otto") == 1               # each has their own
    assert as_role("demo_web", ASK, "hold", "olli") == 1        # never limited
    as_role("postgres", LATER, "9 min")
    with pytest.raises(TOO_MANY, match="Wait 1 min"):
        each(as_role, 62, 62)
    as_role("postgres", LATER, "1 min")
    assert each(as_role, 62, 121) == 60
    with pytest.raises(TOO_MANY):
        each(as_role, 122, 122)


def test_the_same_content_for_each_device_is_a_change_for_each(as_role, fleet):
    """What a wrong change to the whole fleet looks like."""
    same = ("INSERT INTO platform.request (kind, serial, args, requested_by) "
            "SELECT 'configure', s, %s, 'olli' FROM unnest(%s::text[]) s")
    for domain, devices in (("telemetry", fleet), ("health", fleet[:20])):
        assert as_role("demo_web", same, Jsonb({"domain": domain, "content": {"interval_s": 1}}), devices) == len(devices)
    with pytest.raises(TOO_MANY):
        as_role("demo_web", same, Jsonb({"domain": "health", "content": {"interval_s": 1}}), fleet[20:21])


def test_the_next_waits_for_the_oldest_of_them_only(as_role, fleet):
    each(as_role, 1, 20)
    as_role("postgres", LATER, "7 min")
    each(as_role, 21, 60)
    with pytest.raises(TOO_MANY, match="Wait 3 min"):
        each(as_role, 61, 61)
    as_role("postgres", LATER, "3 min")
    assert each(as_role, 61, 80) == 20
    with pytest.raises(TOO_MANY, match="Wait 7 min"):
        each(as_role, 81, 81)


def test_switching_off_is_always_taken_and_is_no_change_of_the_operators(as_role, fleet):
    """Whoever may do it may also hold every device."""
    assert each(as_role, 1, 200, content="{}") == 200
    assert each(as_role, 1, 60) == 60
    with pytest.raises(TOO_MANY):
        each(as_role, 61, 61)
    assert each(as_role, 1, 200, content="{}") == 200


def test_only_what_a_device_may_get_counts_for_the_operator(as_role, fleet):
    for _ in range(3):
        assert each(as_role, 1, 59) == 59                       # the same content: once
    as_role("demo_worker", "UPDATE platform.request SET state = 'failed' WHERE args->>'domain' IN ('d3', 'd4')")
    assert each(as_role, 60, 62) == 3
    with pytest.raises(TOO_MANY):
        each(as_role, 63, 63)
    assert each(as_role, 1, 60, who="otto", content='{"a": 2}') == 60
    as_role("postgres", LATER, "10 min")
    assert each(as_role, 1, 59) == 59                           # another's was there meanwhile, so it is new again
    with pytest.raises(TOO_MANY):
        each(as_role, 63, 64)


def test_whoever_waits_as_long_as_told_may(as_role, fleet):
    """By both limits: the later time is told, whichever it is."""
    change(as_role, 15, who="otto")
    as_role("postgres", LATER, "8 min")
    each(as_role, 1, 60)
    with pytest.raises(TOO_MANY, match="olli may send at most 60 changes in 10 mins. Wait 10 min") as e:
        change(as_role, 1, first=20)
    assert e.value.diag.constraint_name == "by_operator"
    with pytest.raises(TOO_MANY, match="SN-9 gets at most 15 changes.* Wait 2 min") as e:
        change(as_role, 1, first=20, who="otto")
    assert e.value.diag.constraint_name == "to_device"
    as_role("postgres", LATER, "9 min")
    change(as_role, 1, first=30, who="otto")
    with pytest.raises(TOO_MANY, match="SN-9 gets at most 15 changes.* Wait 3 min"):        # olli's own would be 1 min
        change(as_role, 1, first=40)


def test_the_number_for_an_operator_is_followed_at_once(as_role, fleet):
    each(as_role, 1, 10)
    as_role("postgres", "UPDATE platform.sending_limit SET by_operator = 10 WHERE what = 'change'")
    with pytest.raises(TOO_MANY, match="olli may send at most 10 changes"):
        each(as_role, 11, 11)
    as_role("postgres", "UPDATE platform.sending_limit SET by_operator = NULL, operator_in = NULL WHERE what = 'change'")
    assert each(as_role, 11, 200) == 190


REFUSED = "INSERT INTO platform.audit (actor, action, detail) VALUES (%s, 'too_many_refused', %s)"
ALARMS = "SELECT serial, kind, count, detail FROM platform.alarm WHERE closed_at IS NULL ORDER BY serial"


def test_others_are_told_of_an_operator_who_sends_too_much(as_role):
    def refuse(who, why, limit):
        as_role("demo_web", REFUSED, who, Jsonb({"why": why, "limit": limit}))
    for who, limit in (("olli", "to_device"), ("nobody", "by_operator"), ("SN-9", "by_operator")):
        refuse(who, "one device", limit)
    as_role("demo_web", REFUSED.replace("too_many_refused", "command"), "olli", Jsonb({"limit": "by_operator"}))
    assert as_role("demo_web", ALARMS) == []
    refuse("olli", "first", "by_operator")
    refuse("mia", "third", "by_operator")
    refuse("olli", "second", "by_operator")
    asks = ". Is it a script, or somebody else with the password?"
    assert as_role("demo_web", ALARMS) == [("*mia", "operator_limit", 1, "third" + asks),
                                           ("*olli", "operator_limit", 2, "second" + asks)]
    as_role("demo_web", "UPDATE platform.alarm SET closed_at = now(), closed_by = 'mia'")
    refuse("olli", "again", "by_operator")
    assert as_role("demo_web", ALARMS) == [("*olli", "operator_limit", 1, "again" + asks)]


def test_whose_limit_it_was_is_said_for_each_kind(as_role, fleet):
    as_role("demo_publisher", "INSERT INTO platform.release (version, counter) VALUES ('1.1.0', 0)")
    as_role("postgres", "UPDATE platform.sending_limit SET by_operator = 2 WHERE by_operator IS NOT NULL")
    for sql, *args in ((SEND, "SN-9", PING, "olli", 3), (SEND, "SN-9", OFF, "olli", 3), (ROLLOUT, "1.1.0", False, "mia", "mia"),
                       (RESTART_OF, "F-3", "mia")):
        with pytest.raises(TOO_MANY) as e:
            for n in range(3):
                as_role("demo_web", sql, *(f"F-{n + 1}" if a == "F-3" else a for a in args))
        assert e.value.diag.constraint_name == "by_operator", sql
    as_role("postgres", "UPDATE platform.sending_limit SET by_operator = 100 WHERE by_operator IS NOT NULL")
    with pytest.raises(TOO_MANY) as e:
        as_role("demo_web", SEND, "SN-9", PING, "olli", 11)
    assert e.value.diag.constraint_name == "to_device"


@pytest.fixture
def web():
    """Connections of the web part, whose rows are really written: to try several at once."""
    made = []

    def connect():
        c = psycopg.connect(DSN)
        made.append(c)
        c.execute("SET ROLE demo_web")
        c.commit()
        return c
    with psycopg.connect(DSN, autocommit=True) as admin:
        admin.execute("INSERT INTO platform.operator VALUES ('olli', 'x', true, false, false)")
        admin.execute("INSERT INTO platform.device (serial, expected) VALUES ('SN-9', true)")
        yield connect
        for c in made:
            c.close()
        for sql in ("command", "request", "device WHERE serial = 'SN-9'", "operator WHERE name = 'olli'"):
            admin.execute("DELETE FROM platform." + sql)


@pytest.mark.parametrize("most, one_more", [
    ((SEND, ("SN-9", PING, "olli", 10)), (SEND, ("SN-9", PING, "olli", 1))),
    ((CHANGE, ("SN-9", "telemetry", 0, "olli", 15)), (CHANGE, ("SN-9", "telemetry", 20, "olli", 1))),
    ((EACH.replace("'F-' || 1 + n %% 40", "'SN-9'"), ('{"a": 1}', "olli", 1, 60)),
     (CHANGE, ("SN-9", "telemetry", 20, "olli", 1)))])
def test_two_at_the_same_moment_dont_both_get_the_last_place(web, most, one_more):
    a, b = web(), web()
    a.execute(*most)
    got = []

    def second():
        try:
            b.execute(*one_more)
            got.append("sent")
        except TOO_MANY:
            got.append("too many")
    t = threading.Thread(target=second)
    t.start()
    t.join(1)
    assert t.is_alive() and not got         # it waits for the first one's end
    a.commit()
    t.join(5)
    assert got == ["too many"]


def test_nobody_counts_with_an_old_view(web):
    """Whoever controls the web part chooses how its transactions see the others, and when they begin."""
    old = web()
    old.execute("SELECT now()")
    old.execute(SEND, ("SN-9", PING, "olli", 1))
    assert old.execute("SELECT created_at > now() FROM platform.command").fetchone()[0]
    old.execute(CHANGE, ("SN-9", "telemetry", 0, "olli", 1))
    assert old.execute("SELECT requested_at > now() FROM platform.request").fetchone()[0]
    old.commit()
    for level in (psycopg.IsolationLevel.REPEATABLE_READ, psycopg.IsolationLevel.SERIALIZABLE):
        for sql in ((SEND, ("SN-9", PING, "olli", 1)), (CHANGE, ("SN-9", "telemetry", 0, "olli", 1))):
            c = web()
            c.isolation_level = level
            with pytest.raises(errors.InsufficientPrivilege):
                c.execute(*sql)


# --- The whole fleet, held with one switch (docs/data-model.md, section 3) ---------------------

HOLD = "INSERT INTO platform.fleet_hold (reason, held_by) VALUES ('x', %s)"
LIFT = "UPDATE platform.fleet_hold SET lifted_by = %s, lift_reason = 'y', per_second = 5 WHERE lifted_at IS NULL"


def may_publish(as_role, serial, rest="telemetry"):
    """Whether the broker would take it: `d2c/<serial>/#` is a released device's."""
    rules = as_role("demo_emqx", "SELECT action, topic FROM broker.rules('devices', %s)", serial)
    return ("publish", f"d2c/{serial}/#") in rules or ("publish", f"d2c/{serial}/{rest}") in rules


def test_who_holds_the_fleet_and_who_lifts_it(as_role):
    for who in ("rita", "mia"):
        with pytest.raises(errors.InsufficientPrivilege):
            as_role("demo_web", HOLD, who)
    assert as_role("demo_web", HOLD, "olli") == 1
    for who in ("olli", "mia"):
        with pytest.raises(errors.InsufficientPrivilege):
            as_role("demo_web", LIFT, who)
    with pytest.raises(errors.UniqueViolation):     # one at a time
        as_role("demo_web", HOLD, "olli")
    assert as_role("demo_web", LIFT, "rita") == 1
    assert as_role("postgres", "SELECT lifted_at IS NOT NULL FROM platform.fleet_hold") == [(True,)]
    assert as_role("demo_web", HOLD, "olli") == 1   # and again


def test_a_hold_that_was_lifted_stays_so_and_nobody_rewrites_one(as_role):
    as_role("demo_web", HOLD, "olli")
    as_role("demo_web", LIFT, "rita")
    with pytest.raises(errors.CheckViolation):
        as_role("demo_web", "UPDATE platform.fleet_hold SET lift_reason = 'z', lifted_by = 'rita'")
    for sql in ("UPDATE platform.fleet_hold SET lifted_at = NULL", "UPDATE platform.fleet_hold SET counts_from = 'infinity'",
                "UPDATE platform.fleet_hold SET reason = 'z'", "DELETE FROM platform.fleet_hold",
                "INSERT INTO platform.fleet_hold (reason, held_by, counts_from) VALUES ('x', 'olli', 'infinity')"):
        with pytest.raises(errors.InsufficientPrivilege):
            as_role("demo_web", sql)
    for sql in ("UPDATE platform.fleet_hold SET lifted_by = 'rita'", "INSERT INTO platform.fleet_hold (reason, held_by) VALUES "
                "('x', 'olli')", "DELETE FROM platform.fleet_hold"):
        with pytest.raises(errors.InsufficientPrivilege):
            as_role("demo_worker", sql)


def test_the_broker_gives_nobody_a_released_devices_rights_meanwhile(as_role):
    as_role("postgres", "INSERT INTO platform.device (serial, expected, access) VALUES ('SN-10', true, 'released'), "
            "('SN-11', true, 'limited'), ('SN-12', true, 'blocked')")

    def now():
        return [(may_publish(as_role, s), may_publish(as_role, s, "register")) for s in ("SN-10", "SN-11", "SN-12")]
    before = [(True, True), (False, True), (False, False)]
    assert now() == before
    as_role("demo_web", HOLD, "olli")
    assert now() == before, "the devices get two seconds to be told"
    as_role("postgres", "UPDATE platform.fleet_hold SET counts_from = now()")
    assert now() == [(False, True), (False, True), (False, False)]
    assert as_role("demo_emqx", "SELECT count(*) FROM broker.rules('backend', 'worker')") == [(4,)]
    as_role("demo_web", LIFT, "rita")
    assert now() == before


def test_the_database_itself_writes_it_in_the_audit(as_role):
    as_role("demo_web", HOLD, "olli")
    as_role("demo_web", LIFT, "rita")
    assert as_role("postgres", "SELECT actor, action, detail->>'reason' FROM platform.audit ORDER BY id") == [
        ("olli", "fleet_held", "x"), ("rita", "fleet_lifted", "y")]


def test_only_the_worker_counts_restarts(as_role):
    restart = "INSERT INTO platform.restart (serial, reason, n) VALUES ('SN-9', 'fault', 1)"
    with pytest.raises(errors.InsufficientPrivilege):
        as_role("demo_web", restart)
    assert as_role("demo_worker", restart) == 1
