"""The maker: makes the signing keys of this installation, builds the boot
loader with their public halves, and signs the firmware. It has no network,
and nothing else has the private keys. FOR DEMONSTRATION ONLY: a real
maker's keys are in an HSM, the spare one kept apart from the first.

There are two kinds of board, which differ by whom they trust: those that
connect to the cloud, and those at a site, which know its gateway only. The
CAs are in the signed firmware, so each kind has its own, and its boot
loader refuses the other's.

  /maker     the two private keys; nothing else mounts it
  /firmware  what the boards get: the boot loader, and the version they leave
             the factory with. Those of a site's boards: site-...
  /releases  signed releases, and the public keys, for demo/publish.py.
             Each has the files for a site's boards in a folder of its own
  CAS_FILE   the CAs to trust, from the factory (factory.py, cas_in_use).
             Without it, as in lean-iot-gateway's tests, the boards take
             them from their settings, and there is one kind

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
# Each kind's folder and prefix, its name as the devices say it (run_boards.py), its model in the signed image, whose CAs it has.
KINDS = [("", "demo-firmware", "2f0c9a4e-6d1b-4c55-9a37-5e1f0b7c8d21", "platform"),
         ("site", "demo-site-firmware", "7b1f3f0e-52d4-4a0b-8d0c-9c7a8e6d1f42", "gateways")]
CAS_FILE = os.environ.get("CAS_FILE")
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


def to_trust() -> dict[str, list[dict]] | None:
    """For each kind, by its folder: the CA that is in use and the spare, and no stolen one. Nobody names them by hand."""
    if not CAS_FILE:
        return None
    try:
        cas = json.loads(Path(CAS_FILE).read_text())
    except FileNotFoundError:
        raise SystemExit("maker: the factory hasn't said whom to trust: ./demo.sh up") from None
    trust = {folder: [c for c in cas if c["serves"] == serves and c["state"] != "stolen"] for folder, _, _, serves in KINDS}
    if not all(any(c["state"] == "in use" for c in some) for some in trust.values()):
        raise SystemExit("maker: no CA is in use. A board with this firmware could reach nobody")
    return trust


def build(tmp: Path, keys: list[Path], model: str, cas: list[dict]) -> None:
    """The boot loader and the firmware, with the public halves of the keys in them, and the CAs."""
    public = []
    for key in keys:
        public.append(tmp / f"{key.stem}.pub.pem")
        public[-1].write_bytes(ser.load_pem_private_key(key.read_bytes(), None).public_key().public_bytes(
            ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo))
    trusted = [tmp / f"ca-{c['sha256']}.pem" for c in cas]
    for path, c in zip(trusted, cas, strict=True):
        path.write_text(c["pem"])
    run("cmake", "-S", "firmware", "-B", str(FW), f"-DIOTC_BOOT_KEYS={';'.join(map(str, public))}", f"-DIOTC_BOOT_MODEL={model}",
        f"-DIOTC_FW_CAS={';'.join(map(str, trusted))}")
    run("cmake", "--build", str(FW), "--target", "bootloader.axf", "iotc_ref_a.axf", "iotc_ref_b.axf")


def kinds(trust: dict | None) -> list[tuple[str, str, list[dict]]]:
    """Of each kind to build: its folder, its model and its CAs."""
    return [(folder, model, trust[folder] if trust else []) for folder, _, model, _ in KINDS[:None if trust else 1]]


def fingerprints(trust: dict | None) -> dict[str, list[str]]:
    return {folder: [c["sha256"] for c in cas] for folder, cas in (trust or {}).items()}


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
    trust = to_trust()
    before = made[newest] if newest in made else json.loads((RELEASES / "accept.json").read_text())
    dropped = [cas for folder, cas in fingerprints(trust).items() if set(before["cas"][folder]) - set(cas)]
    if dropped and not security_fix:
        raise SystemExit("maker: this release no longer trusts a CA whose key was stolen. An older version would bring it back, "
                         "so it must shut them out for good: add --security-fix")
    counter = made.get(newest, {"counter": 0})["counter"] + security_fix
    key = private_key("release")
    with tempfile.TemporaryDirectory() as d:
        for folder, model, cas in kinds(trust):
            build(Path(d), [key, private_key("spare")], model, cas)
            (RELEASES / version / folder).mkdir(parents=True, exist_ok=True)
            for place in "AB":
                write(RELEASES / version / folder / f"{place}.bin", image(
                    FW, Path(d), "iotc_ref", place, version, key=key, counter=counter, pad=False,
                    first=HANGS if broken else None), 0o444)
    write(RELEASES / version / "release.json",
          json.dumps(asked | {"counter": counter, "cas": fingerprints(trust)}).encode(), 0o444)
    print(f"maker: signed {version}" + (", which doesn't start" if broken else "")
          + (", without a CA whose key was stolen" if dropped else "")
          + (". Once a device has confirmed it, no older version starts there again" if security_fix else ""))


def named(folder: str, file: str) -> str:
    return f"{folder}-{file}" if folder else file


def main() -> None:
    if (OUT / "first.bin").exists():
        print("maker: this installation has its firmware already")
        return
    release_key, spare = private_key("release"), private_key("spare")
    trust, firsts = to_trust(), {}
    with tempfile.TemporaryDirectory() as d:
        for folder, model, cas in kinds(trust):
            build(Path(d), [release_key, spare], model, cas)
            firsts[folder] = image(FW, Path(d), "iotc_ref", "A", FACTORY_VERSION, key=release_key, confirm=True)
            write(OUT / named(folder, "bootloader.axf"), (FW / "bootloader.axf").read_bytes(), 0o444)
            # The same for the cloud to read whom it trusts: as a release is, without what a flash needs around it.
            (RELEASES / "factory" / folder).mkdir(parents=True, exist_ok=True)
            write(RELEASES / "factory" / folder / "A.bin", image(
                FW, Path(d), "iotc_ref", "A", FACTORY_VERSION, key=release_key, pad=False), 0o444)
    accept = {"keys": [ser.load_pem_private_key(k.read_bytes(), None).public_key().public_bytes(
        ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo).decode() for k in (release_key, spare)],
        "kinds": [{"folder": folder, "model": name, "model_id": model, "serves": serves}
                  for folder, name, model, serves in KINDS[:len(firsts)]],
        "factory_version": FACTORY_VERSION, "cas": fingerprints(trust)}
    write(RELEASES / "accept.json", json.dumps(accept).encode(), 0o444)
    for folder in reversed(firsts):             # first.bin is the last: it says that all is there
        write(OUT / named(folder, "first.bin"), firsts[folder], 0o444)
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
