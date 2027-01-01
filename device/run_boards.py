"""Runs one emulated board for each device the factory made: the client's
reference firmware with its boot loader, in QEMU. A board resets by itself,
inside QEMU; one whose QEMU ends is started again, as after a power cut.

FOR DEMONSTRATION ONLY: QEMU's board has no source of random numbers, so the
firmware takes them from a seed made here at each start. A real device needs
a real source."""

import os
import secrets
import signal
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

import area         # the client's own, as chip and qemu_run.py
import name_server
from chip import Chip

HOME, FIRMWARE = Path("/boards"), Path("/firmware")
# Two, for the day when the first one's key is stolen.
# In the demo it is empty: whom a board trusts is in its signed firmware. lean-iot-gateway's tests use these from the settings.
CA_FILES = os.environ.get("BROKER_CAS", "platform-ca.der platform-ca-2.der").split()
# Which kind of firmware (maker.py), and what the boards call themselves: an update must be for that.
KIND, MODEL_NAME = os.environ.get("FIRMWARE_KIND", ""), os.environ.get("FIRMWARE_MODEL", "demo-firmware")
# At a site: the name that the gateway's certificate must have, as the site calls its broker otherwise.
NAMED = os.environ.get("BROKER_CERTIFICATE_NAME")
RUN = Path(area.__file__).with_name("qemu_run.py")
# The firmware's settings (app/freertos/iotc_ref_fw.c).
CHIP_FILE, HOST, PORT, CA, TOKEN, KEY, PIN = 15, 16, 17, 18, 19, 20, 21
SESSION_EXPIRY, MODEL, REGISTER, REG_ACK_TIMEOUT, UNIX_TIME, FLASH_FILE, IO, HEALTH = 25, 33, 34, 35, 36, 37, 39, 50
SERVER_NAME = 51

stopping = threading.Event()
running: dict[str, subprocess.Popen] = {}


def settings(home: Path) -> list[tuple[int, bytes | str | int]]:
    named = [(SERVER_NAME, NAMED)] if NAMED else []
    return [*named, (area.SEED, secrets.token_bytes(32)), (HOST, os.environ.get("BROKER_HOST", "emqx.internal")), (PORT, 8883),
            *((CA, (HOME / f).read_bytes()) for f in CA_FILES), (TOKEN, home.name), (KEY, "idevid"),
            (PIN, (home / "pin").read_text()), (SESSION_EXPIRY, 3600), (MODEL, MODEL_NAME), (REGISTER, 1),
            (REG_ACK_TIMEOUT, 2000), (UNIX_TIME, int(time.time())), (IO, 1), (HEALTH, 1),
            (CHIP_FILE, str(home / "state/chip.bin")), (FLASH_FILE, str(home / "state/store.bin"))]


def leave_the_factory(home: Path) -> None:
    """Its flash, with the first version in place A."""
    chip = home / "state/chip.bin"
    if not chip.exists():
        new = chip.with_suffix(".new")
        Chip(new).put("A", (FIRMWARE / f"{KIND}first.bin").read_bytes())
        new.replace(chip)


def board(home: Path) -> None:
    serial = home.name
    leave_the_factory(home)
    here = Path("/tmp") / serial
    here.mkdir(exist_ok=True)
    loads = [(home / "token.area", area.TOKEN_ADDR), (here / "settings.area", area.SETTINGS_ADDR)]
    command = [sys.executable, str(RUN), str(FIRMWARE / f"{KIND}bootloader.axf")]
    for file, address in loads:
        command += ["-device", f"loader,file={file},addr={address:#x},force-raw=on"]
    while not stopping.is_set():
        area.write(here / "settings.area", area.SETTINGS_MAGIC, settings(home))
        p = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, errors="replace")
        running[serial] = p
        if stopping.is_set():
            p.terminate()
        for line in p.stdout:
            print(f"{serial} {line}", end="", flush=True)
        print(f"{serial} ended with {p.wait()}", flush=True)
        stopping.wait(5)


def serve_names() -> None:
    """Without it no board finds the broker: if it fails, the container ends,
    and is started again."""
    try:
        name_server.serve()
    except Exception:
        traceback.print_exc()
        os._exit(1)


def stop(*_) -> None:
    stopping.set()
    for p in list(running.values()):
        p.terminate()


def main() -> None:
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    threading.Thread(target=serve_names, daemon=True).start()
    threads = [threading.Thread(target=board, args=(h,)) for h in sorted(HOME.iterdir()) if h.is_dir()]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    stopping.wait()     # none were asked for: there is nothing to do


if __name__ == "__main__":
    main()
