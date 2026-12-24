"""With nobody answering the name lookups of the worker and the web part:
test.sh sees to that, and runs this in the container they ask."""

import socket
import threading
import time

from conftest import until

SERIAL = "MODEL-0001"


def test_both_go_on(cloud):
    """Longer than two of the worker's regular readings (BAN_SYNC_S=6). No hold
    until the end: it would keep the connection to the broker's API open, and
    nothing would need a lookup."""
    until(lambda: cloud.operator("GET", "/health")[1]["ok"], timeout=40)
    cloud.db.execute("INSERT INTO platform.device (serial, expected) VALUES ('T-LOOKUP', true) ON CONFLICT DO NOTHING")
    asked = set()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("0.0.0.0", 53))
    threading.Thread(target=lambda: [asked.add(s.recvfrom(512)[1][0]) for _ in iter(int, 1)], daemon=True).start()
    slowest, end = 0.0, time.monotonic() + 15
    while time.monotonic() < end:
        began = time.monotonic()
        ident = cloud.command(SERIAL, {"do": "ping"})
        until(lambda i=ident: cloud.command_state(SERIAL, i)["state"] == "answered")
        slowest = max(slowest, time.monotonic() - began)
        time.sleep(0.5)
    began = time.monotonic()
    assert cloud.change("T-LOOKUP", "hold") == ("done", None)       # the address is known from before
    slowest = max(slowest, time.monotonic() - began)
    assert len(asked) == 2, f"only {asked} asked, so this shows nothing about the other"
    assert slowest < 5, f"{slowest:.1f} s"
