"""Deterministic CBOR (RFC 8949, section 4.2.1), the subset the model uses:
unsigned and negative integers, byte strings, text strings, arrays, maps,
false, true and null. No floats, no tags, no indefinite lengths.

encode() writes the deterministic form: each argument in its shortest
form, and map keys in the bytewise order of their encodings. decode() is
the device's checker: it accepts only that form, so a configuration that
decodes is one whose bytes every producer would have written alike.
"""

from __future__ import annotations


class NotDeterministic(ValueError):
    """The bytes aren't deterministic CBOR of the subset."""


def _head(major: int, n: int) -> bytes:
    if n < 24:
        return bytes([major << 5 | n])
    for ai, size in ((24, 1), (25, 2), (26, 4), (27, 8)):
        if n < 1 << (8 * size):
            return bytes([major << 5 | ai]) + n.to_bytes(size, "big")
    raise ValueError("integer too large")


def encode(v) -> bytes:
    if v is False:
        return b"\xf4"
    if v is True:
        return b"\xf5"
    if v is None:
        return b"\xf6"
    if isinstance(v, int):
        return _head(0, v) if v >= 0 else _head(1, -1 - v)
    if isinstance(v, bytes):
        return _head(2, len(v)) + v
    if isinstance(v, str):
        b = v.encode("utf-8")
        return _head(3, len(b)) + b
    if isinstance(v, (list, tuple)):
        return _head(4, len(v)) + b"".join(encode(x) for x in v)
    if isinstance(v, dict):
        items = sorted((encode(k), encode(x)) for k, x in v.items())
        if len({k for k, _ in items}) != len(items):
            raise ValueError("duplicate key")
        return _head(5, len(items)) + b"".join(k + x for k, x in items)
    raise TypeError(f"not in the subset: {type(v).__name__}")


def decode(data: bytes, max_depth: int = 8):
    """The checker: the value, or NotDeterministic."""
    v, end = _item(data, 0, max_depth)
    if end != len(data):
        raise NotDeterministic("bytes after the item")
    return v


def _arg(data: bytes, pos: int) -> tuple[int, int, int]:
    if pos >= len(data):
        raise NotDeterministic("truncated")
    major, ai = data[pos] >> 5, data[pos] & 31
    pos += 1
    if ai < 24:
        return major, ai, pos
    if ai > 27:
        raise NotDeterministic("indefinite length or reserved")
    size = 1 << (ai - 24)
    if pos + size > len(data):
        raise NotDeterministic("truncated")
    n = int.from_bytes(data[pos:pos + size], "big")
    if n < (24 if size == 1 else 1 << (4 * size)):
        raise NotDeterministic("argument not in its shortest form")
    return major, n, pos + size


def _item(data: bytes, pos: int, depth: int):
    if depth < 0:
        raise NotDeterministic("nested too deep")
    start = pos
    major, n, pos = _arg(data, pos)
    if major == 0:
        return n, pos
    if major == 1:
        return -1 - n, pos
    if major in (2, 3):
        if pos + n > len(data):
            raise NotDeterministic("truncated")
        raw = data[pos:pos + n]
        if major == 2:
            return raw, pos + n
        try:
            return raw.decode("utf-8"), pos + n
        except UnicodeDecodeError:
            raise NotDeterministic("text not UTF-8") from None
    if major == 4:
        out = []
        for _ in range(n):
            x, pos = _item(data, pos, depth - 1)
            out.append(x)
        return out, pos
    if major == 5:
        out, last = {}, None
        for _ in range(n):
            kstart = pos
            k, pos = _item(data, pos, depth - 1)
            kbytes = data[kstart:pos]
            if last is not None and kbytes <= last:
                raise NotDeterministic("map keys not in order, or repeated")
            if isinstance(k, (list, dict)):
                raise NotDeterministic("key not a scalar")
            last = kbytes
            out[k], pos = _item(data, pos, depth - 1)
        return out, pos
    if major == 7 and data[start] in (0xF4, 0xF5, 0xF6):
        return {0xF4: False, 0xF5: True, 0xF6: None}[data[start]], pos
    raise NotDeterministic("not in the subset (a tag, a float or a simple value)")
