"""With nobody answering the worker's name lookups: test.sh sees to that,
and runs this in the container the worker asks."""

import socket
import threading
import time

from conftest import until

SERIAL = "MODEL-0001"


def test_the_worker_goes_on(cloud):
    """Longer than two of its regular readings (BAN_SYNC_S=6). No hold
    until the end: it would keep the connection to the broker's API open, and
    nothing would need a lookup."""
    until(lambda: cloud.operator("GET", "/health")[1]["ok"], timeout=40)
    cloud.db.execute("INSERT INTO platform.device (serial, expected) VALUES ('T-LOOKUP', true) ON CONFLICT DO NOTHING")
    asked = []
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("0.0.0.0", 53))
    threading.Thread(target=lambda: [asked.append(s.recv(512)) for _ in iter(int, 1)], daemon=True).start()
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
    assert asked, "the worker asked nobody, so this shows nothing"
    assert slowest < 5, f"{slowest:.1f} s"
