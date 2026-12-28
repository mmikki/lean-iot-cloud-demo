"""What no message of a device may have, whatever its topic."""

import pytest
from demo.contract import Invalid, read_json


@pytest.mark.parametrize("payload", [b'{"a": 1e999}', b'{"a": -1e999}', b'{"a": NaN}', b'{"a": "\\ud800"}', b'{"\\ud800": 1}',
                                     b'{"a": "\\u0000"}', b'{"a": 1' + b"0" * 5000 + b"}", b"[]", b""])
def test_refused(payload):
    with pytest.raises(Invalid):
        read_json(payload)


def test_taken():
    assert read_json('{"a": 1.5e3, "b": "\\ud83d\\ude00 å"}'.encode()) == {"a": 1500.0, "b": "\U0001f600 å"}
