"""What a device sends is untrusted (OPS-3)."""

import json

import dcbor
import pytest
from conftest import until

HOSTILE = {
    "not JSON": ("register", b"\xff\xfe{"),
    "a list": ("register", b"[]"),
    "too large": ("register", json.dumps({"v": 1, "x": "a" * 9000}).encode()),
    "deep": ("register", b'{"a":' * 1500 + b"1" + b"}" * 1500),
    "a NUL": ("register", b'{"v": 1, "req": "\\u0000"}'),
    "against the schema": ("register", b'{"v": 1}'),
    "not a number": ("telemetry", b'{"temp_mc": NaN}'),
    "a number past all": ("telemetry", b'{"temp_mc": 1e999}'),
    "half a character": ("telemetry", b'{"\\ud800": 1}'),
    "text as a number": ("telemetry", b'{"temp_mc": "20"}'),
    "too many numbers": ("telemetry", json.dumps({f"n{i}": i for i in range(17)}).encode()),
    "a huge number": ("telemetry", b'{"temp_mc": 1' + b"0" * 400 + b"}"),
    "a name for a table": ("telemetry", b'{"temp_mc; DROP TABLE": 1}'),
    "a reply to nothing": ("reply", b'{"id": 1}'),
    "not CBOR": ("cfg/state", b"\xff\xff"),
    "CBOR that isn't a map": ("cfg/state", b"\x01"),
    "an unknown domain's content": ("cfg/content", dcbor.encode({"v": 1, "domain": "nosuch", "schema": 1, "content": b"\xa0"})),
    "a number past the column": ("cfg/state", dcbor.encode({"v": 1, "seq": 2**64 - 1, "life": 1, "domains": {
        "telemetry": {"schema": 1, "content": bytes(16), "n": 2**64 - 1, "e": 2**64 - 1}}})),
}


@pytest.mark.parametrize("what", HOSTILE)
def test_hostile_messages_are_dropped_with_an_alarm(cloud, device, what):
    rest, payload = HOSTILE[what]
    d = device(f"T-BAD-{list(HOSTILE).index(what)}")
    cloud.released(d.serial)
    until(lambda: d.answer == "stored")
    d.publish(rest, payload, qos=1)
    until(lambda: "invalid_message" in cloud.alarms(d.serial))
    # The worker goes on, for this device too.
    d.publish("telemetry", {"temp_mc": 20000})
    until(lambda: cloud.one("SELECT count(*) FROM telemetry.reading WHERE serial = %s", d.serial) == 1)


def test_text_from_a_device_is_text(cloud, device):
    """The browser's test opens this device's page: tests/browser.py."""
    d = device("T-TEXT-1")
    d.publish("telemetry", b"x")
    d.publish("<img src=x onerror=alert(1)>", b"x")
    until(lambda: "<img" in cloud.alarms(d.serial).get("refused_publish", {"detail": ""})["detail"])


def test_a_failed_reading_is_kept_as_one(cloud, device):
    d = device("T-NULL-1")
    cloud.released(d.serial)
    until(lambda: d.answer == "stored")
    d.publish("telemetry", {"seq": 1, "temp_mc": None})
    until(lambda: cloud.operator("GET", f"/devices/{d.serial}/telemetry?name=temp_mc")[1]["points"])
    assert cloud.operator("GET", f"/devices/{d.serial}/telemetry?name=temp_mc")[1]["points"][0][1] is None
