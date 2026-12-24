"""Runs one iotc-ref for each device the factory made, and starts it again
when it ends, as a service manager would: exit code 3 is the application
asking for a restart."""

import os
import signal
import subprocess
import threading
import time
from pathlib import Path

HOME = Path(os.environ.get("DEMO_DEVICES_DIR", "/devices"))
stopping = threading.Event()
running: dict[str, subprocess.Popen] = {}


def device(home: Path) -> None:
    serial = home.name
    command = ["iotc-ref", "--host", os.environ.get("BROKER_HOST", "emqx"), "--port", "8883",
               "--ca", str(HOME / "platform-ca.der"), "--module", "/usr/lib/softhsm/libsofthsm2.so",
               "--token", serial, "--key", "idevid", "--pin-file", str(home / "pin"), "--state-dir", str(home / "state"),
               "--register", "--reg-ack-timeout", "2000", "--io", "sim", "--session-expiry", "3600",
               "--model", "demo-sensor"]
    while not stopping.is_set():
        p = subprocess.Popen(command, env={**os.environ, "SOFTHSM2_CONF": str(home / "softhsm2.conf")},
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
        running[serial] = p
        for line in p.stdout:
            print(f"{serial} {line}", end="", flush=True)
        print(f"{serial} ended with {p.wait()}", flush=True)
        stopping.wait(1 if p.returncode == 3 else 5)


def stop(*_) -> None:
    stopping.set()
    for p in running.values():
        p.terminate()


signal.signal(signal.SIGTERM, stop)
signal.signal(signal.SIGINT, stop)
threads = [threading.Thread(target=device, args=(h,)) for h in sorted(HOME.iterdir()) if h.is_dir()]
for t in threads:
    t.start()
    time.sleep(0.3)
for t in threads:
    t.join()
