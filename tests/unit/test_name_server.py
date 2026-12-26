import struct
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[2] / "device"))
from name_server import answer, names  # noqa: E402

KNOWN = names("127.0.0.1 localhost\n::1 localhost\n10.213.77.11 emqx Broker # a note\n\n# 1.2.3.4 no\n")


def question(name, kind=1, head=b"\x12\x34\x01\x00\0\1\0\0\0\0\0\0"):
    return head + b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0" + struct.pack("!HH", kind, 1)


def test_a_name_it_knows():
    assert set(KNOWN) == {"localhost", "emqx", "broker"}
    a = answer(question("EMQX"), KNOWN)
    assert a[:2] == b"\x12\x34" and a[2:4] == b"\x85\x00" and a[6:8] == b"\0\1" and a[-4:] == bytes([10, 213, 77, 11])


def test_what_it_has_no_answer_to():
    other_kind, unknown = answer(question("emqx", kind=28), KNOWN), answer(question("example.com"), KNOWN)
    assert other_kind[3] & 15 == 0 and other_kind[6:8] == b"\0\0"
    assert unknown[3] & 15 == 3 and unknown[6:8] == b"\0\0"


def test_what_is_no_question():
    good = question("emqx")
    assert all(answer(good[:n], KNOWN) is None for n in range(len(good)))
    assert answer(good[:12] + b"\xc0\x0c" + good[14:], KNOWN) is None      # a pointer
    assert answer(good[:2] + b"\x81" + good[3:], KNOWN) is None            # an answer


def test_a_line_that_isnt_whole_harms_no_other():
    """One ended the name server at its start, in CI, and with it every board."""
    for bad in ("10.213.78. emqx", "10.213.78", "1.2.3.400 x", "a.b.c.d x", ".", "... x", "\0 x"):
        assert names(f"{bad}\n10.213.77.11 emqx.internal\n") == {"emqx.internal": b"\x0a\xd5\x4d\x0b"}
