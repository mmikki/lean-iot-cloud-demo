"""Across a restart, in two runs with the worker or the database stopped and
started between them: test.sh."""

import json
from pathlib import Path

import pytest
from conftest import until

KEPT = Path("/state/kept.json")
SERIAL, BOARD = "MODEL-0001", "FW-0003"


@pytest.mark.before
def test_before(cloud):
    until(lambda: cloud.operator("GET", f"/devices/{SERIAL}")[1]["registration"])
    if cloud.operator("GET", f"/devices/{SERIAL}")[1]["access"] != "released":
        cloud.released(SERIAL)
    state = until(lambda: (c := cloud.domain(SERIAL))["status"] == "ok" and c["desired"] and c)
    # An update, whose reading the worker's end interrupts.
    ident = cloud.update(BOARD, "1.1.0")
    until(lambda: cloud.order_state(BOARD, ident) == "taken", timeout=20)
    # A batch for longer than the worker needs to be back.
    cloud.db.execute("INSERT INTO platform.device (serial, expected) SELECT 'T-BKILL-' || n, true FROM generate_series(10, 39) n")
    serials = [f"T-BKILL-{n}" for n in range(10, 40)]
    status, batch = cloud.releaser("POST", "/batches", {"action": "release", "reason": "a test", "devices": serials,
                                                        "per_second": 1})
    assert status == 202
    until(lambda: cloud.one("SELECT count(*) > 1 FROM platform.batch_device WHERE batch = %s AND state = 'done'", batch["id"]))
    KEPT.write_text(json.dumps([state, ident, batch["id"]]))


@pytest.mark.after
def test_after(cloud):
    """The configuration's state is as it was (CFG-1), and everything works:
    nothing was missed, and a command gets its answer."""
    until(lambda: cloud.operator("GET", "/health")[1]["ok"], timeout=40)
    state, order, batch = json.loads(KEPT.read_text())
    assert cloud.domain(SERIAL) == state
    until(lambda: cloud.operator("GET", f"/devices/{SERIAL}")[1]["online"], timeout=40)
    ident = cloud.command(SERIAL, {"do": "ping"})
    until(lambda: cloud.command_state(SERIAL, ident)["state"] == "answered", timeout=40)
    until(lambda: cloud.one("SELECT state = 'done' FROM platform.batch WHERE id = %s", batch), timeout=60)
    assert cloud.one("SELECT count(DISTINCT serial) FROM platform.audit WHERE action = 'release_done' "
                     "AND (detail->>'batch')::bigint = %s", batch) == 30
    print("the update, after the restart:", cloud.order_state(BOARD, order))
    until(lambda: cloud.order_state(BOARD, order) == "installed", timeout=90)
    until(lambda: cloud.rollout(cloud.orders(BOARD)[0]["rollout"])["state"] == "done")
