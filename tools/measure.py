"""How much this demo takes on this computer: docs/limits.md. Sends telemetry
from ten devices at rising rates, five seconds each, and sees what is stored.
Run by tools/measure.sh, against an installation of its own."""

import json
import sys
import time

sys.path.insert(0, "/work/tests/system")
from conftest import Cloud, signed, until  # noqa: E402
from model_device import ModelDevice  # noqa: E402

SECONDS, DEVICES = 5, 10
cloud = Cloud()


def count():
    return cloud.one("SELECT count(*) FROM telemetry.reading WHERE name = 'n' AND serial LIKE 'M-%%'")


devices = []
for i in range(DEVICES):
    cloud.db.execute("INSERT INTO platform.device (serial, expected) VALUES (%s, true)", (f"M-{i}",))
    d = ModelDevice(f"M-{i}", signed(f"M-{i}"))
    d.start()
    until(lambda d=d: d.answer)
    cloud.released(d.serial)
    until(lambda d=d: d.answer == "stored")
    devices.append(d)

total = 0
print("| Messages a second | Sent | Stored | The last one stored after |\n|---|---|---|---|")
for rate in (50, 100, 200, 400, 800, 1600):
    before, n, start = count(), rate * SECONDS, time.monotonic()
    for i in range(n):
        while (wait := start + i / rate - time.monotonic()) > 0:
            time.sleep(min(wait, 0.01))
        devices[i % DEVICES].publish("telemetry", {"n": i, "temp_mc": 20000 + i % 100, "supply_mv": 3300})
    sent_in, end = time.monotonic() - start, time.monotonic()
    last, changed = count() - before, end
    while last < n and time.monotonic() - changed < 3:
        time.sleep(0.05)
        if (now := count() - before) != last:
            last, changed = now, time.monotonic()
    total += last
    print(f"| {n / sent_in:.0f} | {n} | {last} | {changed - end:.1f} s |", flush=True)
    if last < n:
        break

rows = cloud.one("SELECT count(*) FROM telemetry.reading")
cloud.db.execute("VACUUM ANALYZE telemetry.reading")
size = cloud.one("SELECT pg_total_relation_size('telemetry.reading')")
print(json.dumps({"rows": rows, "bytes_a_row_with_indexes": round(size / rows)}))
for d in devices:
    d.stop()
