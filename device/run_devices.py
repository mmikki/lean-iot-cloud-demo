"""Runs one iotc-ref for each device the factory made, and starts it again
when it ends, as a service manager would: exit code 3 is the application
asking for a restart. A device with a forwarder's settings is a site's gateway
(docs/site.md), and is alone in its container.

    run_devices.py break DEMO-0002 sensor|modem|flood      docs/health.md, section 5
    run_devices.py repair DEMO-0002
"""

import contextlib
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from modem import Modem

HOME = Path(os.environ.get("DEMO_DEVICES_DIR", "/devices"))
FAULTS = ("sensor", "modem", "flood")
stopping = threading.Event()
running: dict[str, subprocess.Popen] = {}


class NoisyModem(Modem):
    """The client's own simulated modem, as one that stands beside a source of
    noise: -84 dBm is strong, and -2 dB says that the noise is stronger. Its
    data connection ends again and again. It carries nothing: the device's
    messages go another way, and arrive."""

    def _answer(self, command: str) -> list[str]:
        if command == "AT+QCSQ" and self._stat == 1:
            return ['+QCSQ: "eMTC",-52,-84,90,-17']     # the third is 0.2 dB each, from -20
        return super()._answer(command)

    def trouble(self, over: threading.Event) -> None:
        up_s = 5
        while not over.wait(up_s):
            self.end_data()
            over.wait(3)
            self.open_data()
            up_s = 60


@contextlib.contextmanager
def noisy_modem():
    over = threading.Event()
    with tempfile.TemporaryDirectory() as d, NoisyModem(Path(d) / "modem") as m:
        m.register()
        m.open_data()
        trouble = threading.Thread(target=m.trouble, args=(over,), daemon=True)
        trouble.start()
        try:
            yield ["--modem", str(m.path)]
        finally:
            over.set()
            trouble.join()


def fault(home: Path) -> tuple[str, int]:
    """Which, and when it was made: the same one again is a new start too. Empty: it is well."""
    try:
        with open(home / "fault") as f:
            return f.read(), os.fstat(f.fileno()).st_mtime_ns
    except FileNotFoundError:
        return "", 0


def watch(home: Path, had: tuple[str, int], p: subprocess.Popen) -> None:
    """Ends the device when its fault changes: it starts anew with the other."""
    while p.poll() is None and not stopping.is_set():
        if fault(home) != had:
            p.terminate()
            return
        time.sleep(0.5)


def device(home: Path) -> None:
    serial = home.name
    command = ["iotc-ref", "--host", os.environ.get("BROKER_HOST", "emqx"), "--port", "8883",
               # Two, for the day when the first one's key is stolen.
               "--ca", str(HOME / "platform-ca.der"), "--ca", str(HOME / "platform-ca-2.der"),
               "--module", "/usr/lib/softhsm/libsofthsm2.so",
               "--token", serial, "--key", "idevid", "--pin-file", str(home / "pin"), "--state-dir", str(home / "state"),
               "--register", "--reg-ack-timeout", "2000", "--io", "sim", "--session-expiry", "3600", "--health",
               # Does the cloud still hear it? Twice a day. The monitor that would restart it isn't here.
               "--monitor-check", os.environ.get("CHECK_S", "43200"), "--model", "demo-sensor"]
    if (home / "forwarder.json").exists():
        # Its limit counts what it forwards too: for the site's devices, and for pieces of their firmware.
        command = ["iotc-ref-gateway", *command[1:], "--forwarder", str(home / "forwarder.json"), "--site-dir", "/site",
                   "--publish-limit", "50,200000"]
        command[command.index("--model") + 1] = "demo-gateway"
    elif os.environ.get("CHANGE_EVERY_MS"):
        # For the tests. After 20 changes of a domain at once, a device takes one each 10 minutes.
        command += ["--change-every-ms", os.environ["CHANGE_EVERY_MS"]]
    while not stopping.is_set():
        has = fault(home)
        with noisy_modem() if has[0] == "modem" else contextlib.nullcontext([]) as more:
            if has[0] == "sensor":
                more = ["--io-fail-every", "1"]
            if has[0] == "flood":
                # iotc-ref can't publish without end. So its limit is made as small as
                # it goes, and its telemetry is the flood: a message, and a byte, a second.
                more = ["--publish-limit", "1,1"]
            p = subprocess.Popen(command + more, env={**os.environ, "SOFTHSM2_CONF": str(home / "softhsm2.conf")},
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
            running[serial] = p
            if stopping.is_set():       # asked between the two
                p.terminate()
            threading.Thread(target=watch, args=(home, has, p), daemon=True).start()
            for line in p.stdout:
                print(f"{serial} {line}", end="", flush=True)
            print(f"{serial} ended with {p.wait()}", flush=True)
        stopping.wait(1 if p.returncode == 3 or fault(home) != has else 5)


def stop(*_) -> None:
    stopping.set()
    for p in list(running.values()):
        p.terminate()


def change(serial: str, to: str) -> str:
    known = sorted(h.name for h in HOME.iterdir() if h.is_dir())
    if serial not in known:
        raise SystemExit(f"Only these can break: {', '.join(known)}")
    if to and to not in FAULTS:
        raise SystemExit(f"A fault is one of: {', '.join(FAULTS)}")
    new = HOME / serial / "fault.new"
    new.write_text(to)
    new.replace(HOME / serial / "fault")
    if not to:
        return f"{serial} is well, and starts anew. The page shows it within about a minute."
    return f"{serial} starts anew, with a fault: {to}. The page shows it within about a minute, if the device is released."


def main() -> None:
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    threads = [threading.Thread(target=device, args=(h,)) for h in sorted(HOME.iterdir()) if h.is_dir()]
    for t in threads:
        t.start()
        time.sleep(0.3)
    for t in threads:
        t.join()


if __name__ == "__main__":
    match sys.argv[1:]:
        case []:
            main()
        case ["break", serial, to] if to:
            print(change(serial, to))
        case ["repair", serial]:
            print(change(serial, ""))
        case _:
            raise SystemExit("break DEMO-0002 sensor|modem|flood, or repair DEMO-0002")
