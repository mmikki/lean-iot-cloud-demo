"""What the site's broker writes in its log, and what is read from it. The lines are Mosquitto 2.0.21's own."""

import json

import pytest
from site_broker import DEBUG, MOST, Report

NEW = "1798654842: New client connected from 10.0.0.1:42963 as {} (p5, c1, k60, u'{}')."
DENIED = "1798702128: Denied PUBLISH from {} (d0, q1, r0, m1, '{}', ... (2 bytes))"


@pytest.fixture
def report():
    r = Report(lambda: 5.0)
    assert r.line(NEW.format("SN-1", "SN-1"))
    return r


def test_one_comes(report):
    assert report.came == {"SN-1": [5.0, None]}


@pytest.mark.parametrize("line", [
    "1798654842: Client SN-1 closed its connection.",
    "1798654842: Client SN-1 disconnected.",
    "1798654842: Client SN-1 been disconnected by administrative action.",
    "1798654842: Client SN-1 has exceeded timeout, disconnecting.",
    "1798654842: Bad socket read/write on client SN-1: The connection was lost."])
def test_and_goes(report, line):
    report.clock = lambda: 7.0
    assert report.line(line) and report.came == {"SN-1": [5.0, 7.0]}
    assert not report.line(line)


@pytest.mark.parametrize("line", [
    "1798654842: Client SN-1 already connected, closing old connection.",
    "1798654842: New connection from 10.0.0.1:42963 on port 8883.",
    NEW.format("SN-1", "SN-2"),             # no certificate should have such a name
    "1798654842: Client SN-9 disconnected.",
    "1798702129: Received DISCONNECT from SN-1",
    "Client SN-1 disconnected."])
def test_what_says_nothing_of_it(report, line):
    assert not report.line(line) and report.came == {"SN-1": [5.0, None]}


def test_a_refused_message_is_its_senders_whatever_its_topic_says(report):
    assert report.line(DENIED.format("SN-1", "d2c/x', ... Denied PUBLISH from SN-2 (d0"))
    assert report.line(DENIED.format("SN-3", "a")) and report.line(DENIED.format("SN-1", "a"))
    assert list(report.denied.items()) == [("SN-3", [1, 5.0]), ("SN-1", [2, 5.0])]        # the newest is last
    assert not report.line("1: Received PUBLISH from SN-1 (d0, q1, r0, m1, '1: Denied PUBLISH from SN-2 (d0', ... (2 bytes))")


def test_it_doesnt_grow_without_end(report):
    for n in range(MOST + 50):
        report.line(NEW.format(f"X-{n}", f"X-{n}"))
        report.line(f"1: Client X-{n} disconnected.")
        report.line(DENIED.format(f"X-{n}", "a"))
    report.line(NEW.format("Y", "Y"))
    assert len(report.denied) == MOST and len(report.came) == MOST + 2      # and those that are connected
    assert report.came["SN-1"] == [5.0, None] and f"X-{MOST + 49}" in report.came


def test_what_it_leaves_for_the_program(report, tmp_path):
    report.write(tmp_path / "seen.json")
    assert json.loads((tmp_path / "seen.json").read_text()) == {"came": {"SN-1": [5.0, None]}, "denied": {}}


def test_the_containers_log_is_as_long_as_before():
    for line in (NEW.format("SN-1", "SN-1"), "1: Client SN-1 disconnected.", "1: Warning: File /x has a fault."):
        assert not DEBUG.fullmatch(line)
    for line in (DENIED.format("SN-1", "a"), "1: Sending PUBACK to SN-1 (m1, rc135)", "1: Received SUBSCRIBE from SN-1",
                 "1: \td2c/# (QoS 1)", "1: No will message specified."):
        assert DEBUG.fullmatch(line)
