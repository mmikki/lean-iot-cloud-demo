"""A device whose last messages the broker never acknowledged, and that was
held while it was away. test.sh stops the broker's work, so that they stay
unacknowledged, and ends it, runs `away`, and starts the broker again for
`back`. Since the client's release 0.8.0 they come after the release. An older
device sends them at once, and the broker refuses them: they are lost."""

import json
import time
from pathlib import Path

import pytest
from conftest import until

SERIAL = "DEMO-0001"
KEPT = Path("/state/old-message.json")


def newest(cloud):
    return cloud.one("SELECT max(value)::int FROM telemetry.reading WHERE serial = %s AND name = 'seq' "
                     "AND received_at > (SELECT received_at FROM platform.registration r JOIN platform.device d "
                     "ON d.registration = r.id WHERE d.serial = %s)", SERIAL, SERIAL)


@pytest.mark.before
def test_it_sends_every_second(cloud):
    until(lambda: cloud.operator("GET", f"/devices/{SERIAL}")[1]["online"], timeout=40)
    if cloud.operator("GET", f"/devices/{SERIAL}")[1]["access"] != "released":
        cloud.released(SERIAL)
    assert cloud.configure(SERIAL, {"enabled": True, "interval_s": 1}) == ("done", None)
    n = until(lambda: newest(cloud), timeout=20)
    until(lambda: newest(cloud) >= n + 3, timeout=20)


@pytest.mark.away
def test_it_is_held_while_the_broker_is_away(cloud):
    """By the administrator, in the database: the worker holds a device only
    with the broker, and would do it after the device had come back."""
    KEPT.write_text(json.dumps(newest(cloud)))
    cloud.db.execute("UPDATE platform.device SET access = 'limited', access_reason = 'a test', access_at = now() "
                     "WHERE serial = %s", (SERIAL,))


@pytest.mark.back
def test_its_old_messages_come_after_the_release(cloud):
    last = json.loads(KEPT.read_text())

    def seen():
        """Of the messages that it sent before the broker's end, but surely
        after the last one that we got: the second and the third."""
        return cloud.one("SELECT count(DISTINCT value) FROM telemetry.reading WHERE serial = %s AND name = 'seq' "
                         "AND value IN (%s, %s) AND received_at > (SELECT access_at FROM platform.device WHERE serial = %s)",
                         SERIAL, last + 2, last + 3, SERIAL)

    def back_and_held():
        d = cloud.operator("GET", f"/devices/{SERIAL}")[1]
        return d["online"] and d["registration"]["answer"] == "hold"
    until(back_and_held, timeout=90)
    time.sleep(3)
    assert seen() == 0 and "refused_publish" not in cloud.alarms(SERIAL)
    cloud.released(SERIAL)
    until(lambda: seen() == 2)
    assert "refused_publish" not in cloud.alarms(SERIAL)
