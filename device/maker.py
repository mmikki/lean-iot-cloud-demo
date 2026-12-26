"""The maker: makes the signing keys of this installation, builds the boot
loader with their public halves, and signs the firmware. It has no network,
and nothing else has the private keys. FOR DEMONSTRATION ONLY: a real
maker's keys are in an HSM, the spare one kept apart from the first.

  /maker     the two private keys; nothing else mounts it
  /firmware  what the boards get: the boot loader, and the version they leave
             the factory with
  /releases  signed releases, and the public keys, for demo/publish.py

    maker.py                                              at the first start
    maker.py release 1.1.0 [--security-fix] [--broken]    another version
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec

SRC, FW = Path("/src"), Path("/src/build/fw")
KEYS, OUT, RELEASES = Path("/maker"), Path("/firmware"), Path("/releases")
FACTORY_VERSION = "1.0.0"
MODEL = "demo-firmware"     # as the devices name themselves (run_boards.py)
HANGS = b"\xfe\xe7"         # b . : what a broken version does first

sys.path.append(str(SRC / "tests/firmware"))
from chip import image  # noqa: E402  the client's own: it calls MCUboot's imgtool


def write(path: Path, data: bytes, mode: int) -> None:
    """Whole or not at all: a start that was cut off is done again."""
    new = path.with_name(path.name + ".new")
    new.unlink(missing_ok=True)
    fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    new.replace(path)


def private_key(name: str) -> Path:
    path = KEYS / f"{name}.pem"
    if not path.exists():
        key = ec.generate_private_key(ec.SECP256R1())
        write(path, key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()), 0o400)
    return path


def run(*command: str) -> None:
    done = subprocess.run(command, cwd=SRC, capture_output=True, text=True)
    if done.returncode:
        raise SystemExit(f"maker: {command[0]} failed:\n{done.stdout[-2000:]}{done.stderr[-2000:]}")


def build(tmp: Path, keys: list[Path]) -> None:
    """The boot loader and the firmware, with the public halves of the keys in them."""
    public = []
    for key in keys:
        public.append(tmp / f"{key.stem}.pub.pem")
        public[-1].write_bytes(ser.load_pem_private_key(key.read_bytes(), None).public_key().public_bytes(
            ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo))
    run("cmake", "-S", "firmware", "-B", str(FW), f"-DIOTC_BOOT_KEYS={';'.join(map(str, public))}")
    run("cmake", "--build", str(FW), "--target", "bootloader.axf", "iotc_ref_a.axf", "iotc_ref_b.axf")


def number(version: str) -> tuple[int, ...]:
    """Three numbers, as an image's header has room for."""
    if not re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", version, re.ASCII):
        raise SystemExit("maker: a version has three numbers, such as 1.1.0")
    n = tuple(map(int, version.split(".")))
    if n[0] > 255 or n[1] > 255 or n[2] > 65535:
        raise SystemExit("maker: a version is at most 255.255.65535")
    return n


def release(version: str, security_fix: bool, broken: bool) -> None:
    """Sign a version, for both places. The demo has one firmware: its versions
    differ by their number, and a broken one hangs at its first instruction."""
    if not (OUT / "first.bin").exists():
        raise SystemExit("maker: there are no keys yet: ./demo.sh up")
    asked = {"security_fix": security_fix, "broken": broken}
    made = {p.parent.name: json.loads(p.read_text()) for p in RELEASES.glob("*/release.json")}
    if version in made:
        if {k: made[version][k] for k in asked} != asked:
            raise SystemExit(f"maker: {version} is made already, and otherwise. A release is never changed: take a new version")
        print(f"maker: {version} is signed already")
        return
    newest = max([FACTORY_VERSION, *made], key=number)
    if number(version) <= number(newest):
        raise SystemExit(f"maker: a new version is higher than the last one, {newest}")
    counter = made.get(newest, {"counter": 0})["counter"] + security_fix
    key = private_key("release")
    (RELEASES / version).mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as d:
        build(Path(d), [key, private_key("spare")])
        for place in "AB":
            write(RELEASES / version / f"{place}.bin", image(
                FW, Path(d), "iotc_ref", place, version, key=key, counter=counter, pad=False,
                first=HANGS if broken else None), 0o444)
    write(RELEASES / version / "release.json", json.dumps(asked | {"counter": counter}).encode(), 0o444)
    print(f"maker: signed {version}" + (", which doesn't start" if broken else "")
          + (". Once a device has confirmed it, no older version starts there again" if security_fix else ""))


def main() -> None:
    if (OUT / "first.bin").exists():
        print("maker: this installation has its firmware already")
        return
    release_key, spare = private_key("release"), private_key("spare")
    with tempfile.TemporaryDirectory() as d:
        build(Path(d), [release_key, spare])
        first = image(FW, Path(d), "iotc_ref", "A", FACTORY_VERSION, key=release_key, confirm=True)
    accept = {"keys": [ser.load_pem_private_key(k.read_bytes(), None).public_key().public_bytes(
        ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo).decode() for k in (release_key, spare)],
        "model": MODEL, "model_id": (FW / "keys/model").read_text().strip()}
    write(RELEASES / "accept.json", json.dumps(accept).encode(), 0o444)
    write(OUT / "bootloader.axf", (FW / "bootloader.axf").read_bytes(), 0o444)
    write(OUT / "first.bin", first, 0o444)      # the last: it says that all is there
    print(f"maker: made two signing keys, a boot loader, and firmware {FACTORY_VERSION}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="./demo.sh")
    order = parser.add_subparsers(dest="order").add_parser("release")
    order.add_argument("version")
    order.add_argument("--security-fix", action="store_true", help="shuts the older versions out for good")
    order.add_argument("--broken", action="store_true", help="one that doesn't start, to see the way back")
    asked = parser.parse_args()
    if asked.order:
        release(asked.version, asked.security_fix, asked.broken)
    else:
        main()
