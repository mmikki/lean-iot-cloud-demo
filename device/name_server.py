"""A name server for the emulated boards, which have no hosts file. It knows
the names in this container's own (docs/architecture.md, A-13), IPv4 only,
and forwards nothing."""

import ipaddress
import socket
import struct
from pathlib import Path

A, IN = 1, 1
NO_ERROR, NO_SUCH_NAME = 0, 3


def names(hosts: str) -> dict[str, bytes]:
    out = {}
    for line in hosts.splitlines():
        address, *of = line.split("#")[0].split() or [""]
        try:
            out.update({name.lower(): ipaddress.IPv4Address(address).packed for name in of})
        except ValueError:      # IPv6, or a line that isn't whole
            continue
    return out


def answer(question: bytes, known: dict[str, bytes]) -> bytes | None:
    """The answer to one question; None if it isn't one."""
    if len(question) < 12 or question[2] & 0xF8 or question[4:6] != b"\0\1":
        return None
    labels, at = [], 12
    while at < len(question) and question[at]:
        n = question[at]
        if n > 63 or at + 1 + n > len(question):
            return None
        labels.append(question[at + 1:at + 1 + n].decode("ascii", "replace").lower())
        at += 1 + n
    end = at + 5
    if end > len(question):
        return None
    kind, network = struct.unpack("!HH", question[at + 1:end])
    address = known.get(".".join(labels))
    found = address is not None and (kind, network) == (A, IN)
    head = question[:2] + struct.pack("!HHHHH", 0x8400 | (question[2] & 1) << 8 |
                                      (NO_SUCH_NAME if address is None else NO_ERROR), 1, int(found), 0, 0)
    record = b"\xc0\x0c" + struct.pack("!HHIH", A, IN, 60, 4) + address if found else b""
    return head + question[12:end] + record


def serve(at: tuple[str, int] = ("127.0.0.1", 53)) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(at)
        while True:
            question, who = s.recvfrom(512)
            # Read each time: Podman may still be writing it when this starts.
            known = names(Path("/etc/hosts").read_text())
            if (reply := answer(question, known)) is not None:
                s.sendto(reply, who)
