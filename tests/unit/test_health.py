"""The health report (docs/health.md): what is taken, and what two of them say together."""

import copy
import datetime as dt
import json
from pathlib import Path

import pytest
from demo.contract import Invalid, check_known
from demo.health import going_on, since

EXAMPLES = json.loads((Path(__file__).resolve().parents[2] / "contract/schemas/health.schema.json").read_text())["examples"]
START = dt.datetime(2026, 12, 28, tzinfo=dt.UTC)


def changed(change):
    body = copy.deepcopy(EXAMPLES[1])
    change(body)
    return body


@pytest.mark.parametrize("change", [
    lambda b: None,
    lambda b: b["client"].update(new_count=1),
    lambda b: b["client"]["ended"].update(quic=1),
    lambda b: b["cellular"]["tech_s"].update(sixg=1),
    lambda b: b["problems"][0].update(severity="high"),
    lambda b: b.update(tank={"litres": 4}),
], ids=["the example", "a field", "a reason", "a technology", "a problem's field", "the product's own part"])
def test_what_a_newer_device_adds_is_taken(change):
    check_known("health", changed(change))


@pytest.mark.parametrize("change", [
    lambda b: b.update(v=2),
    lambda b: b.pop("problems"),
    lambda b: b["client"].update(connects="many"),
    lambda b: b["app"].update(done=-1),
    lambda b: b["app"].update(done=2**32),
    lambda b: b["client"]["ended"].update(quic="x"),
    lambda b: b["client"]["ended"].update({"<img>": 1}),
    lambda b: b["client"].update({"<img>": 1}),
    lambda b: b.update({"<img>": {}}),
    lambda b: b.update(tank=4),
    lambda b: b["problems"].append({"code": "<img>", "since_s": 1}),
    lambda b: b["problems"].extend({"code": f"p{n}", "since_s": 1} for n in range(8)),
    lambda b: b["link"].update(type="satellite"),
    lambda b: b.update({f"part{n}": {} for n in range(20)}),
], ids=["another version", "no problems' list", "text as a count", "negative", "too large", "a new reason's text",
        "HTML as a reason", "HTML as a field", "HTML as a part", "a part that is a number", "HTML as a problem",
        "too many problems", "an unknown link", "too many parts"])
def test_what_we_know_must_be_right(change):
    with pytest.raises(Invalid):
        check_known("health", changed(change))


def report(after_s, uptime_s, expected=None, done=None):
    work = {} if expected is None else {"app": {"expected": expected, "done": done}}
    return START + dt.timedelta(seconds=after_s), {"uptime_s": uptime_s, **work}


@pytest.mark.parametrize("old, new, restarted, work", [
    (None, report(0, 60, 12, 10), False, (12, 10)),
    (report(0, 1000, 200, 190), report(3600, 4600, 920, 900), False, (720, 710)),
    (report(0, 1000, 200, 190), report(3600, 4600, 920, 190), False, (720, 0)),
    (report(0, 1000, 200, 190), report(3600, 60, 12, 0), True, (12, 0)),
    # It ran for a minute, and a new start has run for longer since.
    (report(0, 60, 200, 190), report(3600, 1800, 360, 0), True, (360, 0)),
    # The same, soon after.
    (report(0, 15, 13, 0), report(90, 24, 20, 20), True, (20, 20)),
    # Its clock is a little wrong: 1 % in QEMU.
    (report(0, 90000, 200, 190), report(86400, 90000 + 85536, 300, 290), False, (100, 100)),
    # The counters went back, whatever the uptime says.
    (report(0, 1000, 200, 190), report(3600, 4600, 10, 10), True, (10, 10)),
    (report(0, 1000), report(3600, 4600, 30, 0), False, (30, 0)),
    (report(0, 1000, 5, 5), report(3600, 4600), False, None),
])
def test_two_reports(old, new, restarted, work):
    assert since(old, new) == {"restarted": restarted, "work": work and dict(zip(("expected", "done"), work, strict=True))}


def test_a_problem_that_ended_goes_on_no_more():
    assert going_on(EXAMPLES[1]) == ["sensor_read"]
