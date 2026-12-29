"""The demo factory: runs once, before anything else, and makes every key,
certificate and password of this installation. FOR DEMONSTRATION ONLY: a
real manufacturer's CA key is never on a computer like this one, and a real
device makes its key in its secure element.

Each directory under /out is a volume of its own, for one part alone:
  ca       both CAs' keys, for the tests' extra devices; nothing else mounts it
  db       PostgreSQL's administrator's password
  setup    what db/setup.py needs: all database passwords, the operators', the devices' names
  emqx     both CAs, the broker's database password, the worker's API key
  worker   the platform's CA, its passwords
  tls      a volume in each: ca, the platform CA's key, for the renewer alone; broker and worker, their certificates with
           their keys, which the renewer makes (renewer.py)
  web      its database password
  devices  each device's token, and the platform's CA
  model    the model device's key and certificate (model_device.py)
  publisher  its database password (demo/publish.py)
  boards   each emulated board's token, and the platform's CA (run_boards.py)
"""

import datetime as dt
import json
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

OUT = Path(os.environ.get("DEMO_OUT", "/out"))
MODULE = "/usr/lib/softhsm/libsofthsm2.so"
# Who runs in each container, so that each can read its own files and no more.
OWNER = {"db": 999, "emqx": 1000, "worker": 10001, "web": 10002, "setup": 10003, "devices": 10004, "model": 10005,
         "boards": 10007, "publisher": 10008, "ca": 0}
PEM = ser.Encoding.PEM
# The firmware's network stack looks up no name without a dot, so the broker has one with.
SERVER_NAMES = ("emqx", "emqx.internal")
RENEWER = 10009
# Without it, as in lean-iot-gateway's tests, the broker's and the worker's first certificates are made here, and the only ones.
RENEWED = os.environ.get("DEMO_RENEWER") == "yes"


def certificate(name: str, public_key, issuer, *, ca=False, server=(), days=365) -> x509.Certificate:
    issuer_key, issuer_cert = issuer
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name),
                         x509.NameAttribute(NameOID.SERIAL_NUMBER, name)])
    now = dt.datetime.now(dt.UTC)
    b = (x509.CertificateBuilder().subject_name(subject)
         .issuer_name(issuer_cert.subject if issuer_cert else subject)
         .public_key(public_key).serial_number(x509.random_serial_number())
         .not_valid_before(now - dt.timedelta(hours=1)).not_valid_after(now + dt.timedelta(days=days))
         .add_extension(x509.BasicConstraints(ca, 0 if ca else None), True)
         .add_extension(x509.SubjectKeyIdentifier.from_public_key(public_key), False)
         .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), False)
         .add_extension(x509.KeyUsage(not ca, False, False, False, False, ca, ca, False, False), True))
    if not ca:
        use = ExtendedKeyUsageOID.SERVER_AUTH if server else ExtendedKeyUsageOID.CLIENT_AUTH
        b = b.add_extension(x509.ExtendedKeyUsage([use]), False)
    if server:
        b = b.add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in server]), False)
    return b.sign(issuer_key, hashes.SHA256())


def new_ca(name: str):
    key = ec.generate_private_key(ec.SECP256R1())
    return key, certificate(name, key.public_key(), (key, None), ca=True, days=3650)


def write(path: Path, data: bytes | str, mode=0o400) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode() if isinstance(data, str) else data)
    path.chmod(mode)


def write_pair(directory: Path, name: str, key, cert) -> None:
    write(directory / f"{name}.pem", cert.public_bytes(PEM))
    write(directory / f"{name}.key", key.private_bytes(PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))


def device(directory: Path, serial: str, issuer) -> None:
    """A device's token: its key is made in it and never leaves; the factory
    signs a certificate for the public half."""
    home = directory / serial
    (home / "tokens").mkdir(parents=True)
    (home / "state").mkdir()
    conf = home / "softhsm2.conf"
    conf.write_text(f"directories.tokendir = /devices/{serial}/tokens\nobjectstore.backend = file\n")
    # While the factory works, the token is under OUT.
    build = home / "build.conf"
    build.write_text(f"directories.tokendir = {home}/tokens\nobjectstore.backend = file\n")
    env = {**os.environ, "SOFTHSM2_CONF": str(build)}
    pin = secrets.token_hex(8)

    def run(*command: str) -> None:
        done = subprocess.run(command, env=env, capture_output=True, text=True)
        if done.returncode:
            raise SystemExit(f"{serial}: {command[0]} failed: {done.stderr}")

    tool = ("pkcs11-tool", "--module", MODULE, "--token-label", serial, "--login", "--pin", pin)
    run("softhsm2-util", "--init-token", "--free", "--label", serial, "--so-pin", secrets.token_hex(8), "--pin", pin)
    run(*tool, "--keypairgen", "--key-type", "EC:prime256v1", "--label", "idevid", "--id", "01", "--usage-sign")
    run(*tool, "--read-object", "--type", "pubkey", "--id", "01", "--output-file", str(home / "pub.der"))
    public = ser.load_der_public_key((home / "pub.der").read_bytes())
    cert = certificate(serial, public, issuer, days=3650)
    (home / "cert.der").write_bytes(cert.public_bytes(ser.Encoding.DER))
    run(*tool, "--write-object", str(home / "cert.der"), "--type", "cert", "--label", "idevid", "--id", "01")
    write(home / "pin", pin)
    for f in ("pub.der", "cert.der", "build.conf"):
        (home / f).unlink()


def board(directory: Path, serial: str, issuer) -> None:
    """An emulated board's token: its key and certificate as an area of its
    flash. The key is made here, as QEMU's board has nowhere to make it."""
    import area     # the client's own, only in the image that runs this

    key, label = ec.generate_private_key(ec.SECP256R1()), "idevid"
    cert = certificate(serial, key.public_key(), issuer, days=3650)
    home, pin = directory / serial, secrets.token_hex(8)
    (home / "state").mkdir(parents=True)
    write(home / "pin", pin)
    write(home / "token.area", area.encode(area.TOKEN_MAGIC, [
        (area.TOKEN_LABEL, serial), (area.TOKEN_PIN, pin),
        (area.TOKEN_KEY, area.token_object(label, key.private_numbers().private_value.to_bytes(32, "big"))),
        (area.TOKEN_CERT, area.token_object(label, cert.public_bytes(ser.Encoding.DER)))]))


def for_the_renewer() -> None:
    """Also for an installation from before there was one. Its old keys for the broker and the worker go: they would be good
    for a year, and nobody uses them."""
    for f in ("key", "pem"):
        write(OUT / f"tls/ca/platform.{f}", (OUT / f"ca/platform.{f}").read_bytes())
        os.chown(OUT / f"tls/ca/platform.{f}", RENEWER, RENEWER)
        for who, where in (("broker", "emqx"), ("worker", "worker")):
            (OUT / where / f"{who}.{f}").unlink(missing_ok=True)
    # In the last two, the renewer gives each file its reader's group.
    for who, mode in (("ca", 0o500), ("broker", 0o755), ("worker", 0o755)):
        (OUT / "tls" / who).mkdir(parents=True, exist_ok=True)
        os.chown(OUT / "tls" / who, RENEWER, RENEWER)
        (OUT / "tls" / who).chmod(mode)


def main() -> None:
    if (OUT / "ca/done").exists():
        if not (OUT / "publisher/db-password").exists():
            raise SystemExit("factory: this installation is from before the software updates. Its keys and data "
                             "don't fit this version: ./demo.sh reset deletes them, then ./demo.sh up")
        if RENEWED:
            for_the_renewer()
        print("factory: this installation has its keys already")
        return
    for d in OWNER:     # whatever a factory that was stopped half-way left behind
        for f in (OUT / d).iterdir() if (OUT / d).exists() else ():
            shutil.rmtree(f) if f.is_dir() else f.unlink()
    manufacturer, platform = new_ca("Demo manufacturer CA"), new_ca("Demo platform CA")
    maker, own = (c[1].public_bytes(PEM) for c in (manufacturer, platform))
    write_pair(OUT / "ca", "manufacturer", *manufacturer)
    write_pair(OUT / "ca", "platform", *platform)

    password = {who: secrets.token_urlsafe(24) for who in ("admin", "worker", "web", "emqx", "publisher")}
    api_secret = secrets.token_urlsafe(24)
    write(OUT / "db/admin-password", password["admin"])

    if not RENEWED:
        key = ec.generate_private_key(ec.SECP256R1())
        write_pair(OUT / "emqx", "broker", key, certificate("emqx", key.public_key(), platform, server=SERVER_NAMES, days=30))
        key = ec.generate_private_key(ec.SECP256R1())
        write_pair(OUT / "worker", "worker", key, certificate("worker", key.public_key(), platform, days=30))
    write(OUT / "emqx/manufacturer-ca.pem", maker)
    write(OUT / "emqx/platform-ca.pem", own)
    write(OUT / "emqx/db-password", password["emqx"])
    # The worker's key for EMQX's API: it may see, end and ban clients, no more.
    write(OUT / "emqx/api-key", f"worker:{api_secret}:administrator:connections,access_control\n")

    write(OUT / "worker/platform-ca.pem", own)
    write(OUT / "worker/db-password", password["worker"])
    write(OUT / "worker/api-secret", api_secret)
    write(OUT / "web/db-password", password["web"])
    write(OUT / "publisher/db-password", password["publisher"])

    serials = [f"DEMO-{n:04}" for n in range(1, int(os.environ.get("DEMO_DEVICES", "3")) + 1)]
    operators = {
        name: {"password": secrets.token_urlsafe(9)} | {r: r == right for r in ("can_operate", "can_release", "can_maintain")}
        for name, right in (("operator", "can_operate"), ("releaser", "can_release"), ("maintainer", "can_maintain"))}
    key, model = ec.generate_private_key(ec.SECP256R1()), "MODEL-0001"
    write_pair(OUT / "model", "model", key, certificate(model, key.public_key(), manufacturer, days=3650))
    write(OUT / "model/platform-ca.pem", own)
    write(OUT / "model/serial", model)
    boards = [f"FW-{n:04}" for n in range(1, int(os.environ.get("DEMO_BOARDS", "3")) + 1)]
    everyone = [*serials, *boards, model]
    write(OUT / "setup/setup.json", json.dumps({"passwords": password, "operators": operators, "devices": everyone}))
    for serial in serials:
        device(OUT / "devices", serial, manufacturer)
    for serial in boards:
        board(OUT / "boards", serial, manufacturer)
    for d in ("devices", "boards"):
        write(OUT / d / "platform-ca.der", platform[1].public_bytes(ser.Encoding.DER))

    for d, uid in OWNER.items():
        for f in ((OUT / d), *(OUT / d).rglob("*")):
            os.chown(f, uid, uid)
    if RENEWED:
        for_the_renewer()
    write(OUT / "ca/done", "")
    print(f"factory: made two CAs, {len(everyone)} devices and new passwords")


if __name__ == "__main__":
    sys.exit(main())
