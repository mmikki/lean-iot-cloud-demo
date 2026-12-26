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
    KEPT.write_text(json.dumps([state, ident]))


@pytest.mark.after
def test_after(cloud):
    """The configuration's state is as it was (CFG-1), and everything works:
    nothing was missed, and a command gets its answer."""
    until(lambda: cloud.operator("GET", "/health")[1]["ok"], timeout=40)
    state, order = json.loads(KEPT.read_text())
    assert cloud.domain(SERIAL) == state
    until(lambda: cloud.operator("GET", f"/devices/{SERIAL}")[1]["online"], timeout=40)
    ident = cloud.command(SERIAL, {"do": "ping"})
    until(lambda: cloud.command_state(SERIAL, ident)["state"] == "answered", timeout=40)
    print("the update, after the restart:", cloud.order_state(BOARD, order))
    until(lambda: cloud.order_state(BOARD, order) == "installed", timeout=90)
    until(lambda: cloud.rollout(cloud.orders(BOARD)[0]["rollout"])["state"] == "done")
