"""The maker: makes the signing keys of this installation, builds the boot
loader with their public halves, and signs the firmware. It has no network,
and nothing else has the private keys. FOR DEMONSTRATION ONLY: a real
maker's keys are in an HSM, the spare one kept apart from the first.

  /maker     the two private keys; nothing else mounts it
  /firmware  what the boards get: the boot loader, and the version they leave
             the factory with
"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec

SRC, FW = Path("/src"), Path("/src/build/fw")
KEYS, OUT = Path("/maker"), Path("/firmware")
FACTORY_VERSION = "1.0.0"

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


def main() -> None:
    if (OUT / "first.bin").exists():
        print("maker: this installation has its firmware already")
        return
    release, spare = private_key("release"), private_key("spare")
    with tempfile.TemporaryDirectory() as d:
        build(Path(d), [release, spare])
        first = image(FW, Path(d), "iotc_ref", "A", FACTORY_VERSION, key=release, confirm=True)
    write(OUT / "bootloader.axf", (FW / "bootloader.axf").read_bytes(), 0o444)
    write(OUT / "first.bin", first, 0o444)      # the last: it says that all is there
    print(f"maker: made two signing keys, a boot loader, and firmware {FACTORY_VERSION}")


if __name__ == "__main__":
    main()
