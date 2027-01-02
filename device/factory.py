"""The demo factory: runs once, before anything else, and makes every key,
certificate and password of this installation. FOR DEMONSTRATION ONLY: a
real manufacturer's CA key is never on a computer like this one, and a real
device makes its key in its secure element.

    factory.py            what is missing, at each ./demo.sh up
    factory.py switch-ca  the platform's second CA in place of its first: ./demo.sh switch-ca

Each directory under /out is a volume of its own, for one part alone:
  ca       three CAs' keys, for the tests' extra devices; nothing else mounts it
  second-ca  the platform's second CA with its key, for the day when the first one's is stolen. Nothing else mounts it; a
           real one is far from the first, and offline
  third-ca   the next spare with its key, made when the cloud goes over to the second. Nothing else mounts it
  cas      who the boards' firmware shall trust: the CAs' certificates and no key, for the maker and the publisher
  db       PostgreSQL's administrator's password
  setup    what db/setup.py needs: all database passwords, the operators', the devices' names
  emqx     the devices' CAs, the broker's database password, the worker's API key
  worker   its passwords
  tls      a volume in each: ca, the key of the platform's CA that is in use, for the renewer alone; broker and worker, their
           certificates with their keys and the CA that they trust, which the renewer makes (renewer.py)
  web      its database password
  devices  each device's token, and the platform's two CAs, as all devices of the cloud's have
  model    the model device's key and certificate (model_device.py)
  publisher  its database password (demo/publish.py)
  boards   each emulated board's token, and the platform's CAs (run_boards.py)
And for the site (docs/site.md):
  gateway      its token, its forwarder's settings and password, and the platform's CAs (run_devices.py)
  site-broker  the gateway's certificate with its key, the manufacturer's CA, and the rules it starts with
  site-program its name and password at the site's broker (site_program.py)
  site-boards  as boards, with the gateways' CA in place of the platform's. It has no second one (docs/production.md)
  site-store   as site-program, for the one that keeps the readings (site_store.py)
  site-list, site-socket, site-state, site-readings, site-store-says  empty, each for the one who writes there
"""

import base64
import datetime as dt
import hashlib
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
         "boards": 10007, "publisher": 10008, "gateway": 10010, "site-broker": 10011, "site-program": 10012,
         "site-store": 10014, "site-readings": 10014, "site-store-says": 10014,
         "site-boards": 10013, "site-list": 10010, "site-socket": 10011, "site-state": 10012,
         "ca": 0, "second-ca": 0, "third-ca": 0, "cas": 0}
PEM = ser.Encoding.PEM
# The firmware's network stack looks up no name without a dot, so the broker has one with.
SERVER_NAMES = ("emqx", "emqx.internal")
RENEWER = 10009
SITE, GATEWAY, SITE_BOARDS = "site-1", "GW-0001", ("FW-0101", "FW-0102")
AT_ITS_DOOR = "FW-0103"         # it is plugged in there, and the cloud doesn't know that it belongs there
GATEWAY_NAME = "gw-0001.gw.demo.internal"
# Without it, as in lean-iot-gateway's tests, the broker's and the worker's first certificates are made here, and the only ones.
RENEWED = os.environ.get("DEMO_RENEWER") == "yes"


def certificate(name: str, public_key, issuer, *, ca=False, server=(), client=False, days=365) -> x509.Certificate:
    """For a client, or for a server with these names. `client`: for both, as a gateway's."""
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
        uses = [ExtendedKeyUsageOID.SERVER_AUTH] if server else []
        uses += [ExtendedKeyUsageOID.CLIENT_AUTH] if client or not server else []
        b = b.add_extension(x509.ExtendedKeyUsage(uses), False)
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


def device(directory: Path, serial: str, issuer, key=None, **more) -> x509.Certificate:
    """A device's token: its key is made in it and never leaves; the factory
    signs a certificate for the public half. Only a gateway's `key` comes from
    outside, as it is in a file too."""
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
    if key is None:
        run(*tool, "--keypairgen", "--key-type", "EC:prime256v1", "--label", "idevid", "--id", "01", "--usage-sign")
    else:
        write(home / "key.pem", key.private_bytes(PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))
        run("softhsm2-util", "--import", str(home / "key.pem"), "--token", serial, "--pin", pin,
            "--label", "idevid", "--id", "01")
        (home / "key.pem").unlink()
    run(*tool, "--read-object", "--type", "pubkey", "--id", "01", "--output-file", str(home / "pub.der"))
    public = ser.load_der_public_key((home / "pub.der").read_bytes())
    cert = certificate(serial, public, issuer, days=3650, **more)
    (home / "cert.der").write_bytes(cert.public_bytes(ser.Encoding.DER))
    run(*tool, "--write-object", str(home / "cert.der"), "--type", "cert", "--label", "idevid", "--id", "01")
    write(home / "pin", pin)
    for f in ("pub.der", "cert.der", "build.conf"):
        (home / f).unlink()
    return cert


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


def site(manufacturer, gateways) -> None:
    """The gateway, and what its site's broker and program need. The two that come to that broker by its socket have names
    that no serial number has, and nobody can guess: a device is named by its certificate there, and gets what its name has."""
    key = ec.generate_private_key(ec.SECP256R1())
    cert = device(OUT / "gateway", GATEWAY, gateways, key, server=(GATEWAY_NAME,), client=True)
    write_pair(OUT / "site-broker", "gateway", key, cert)
    write(OUT / "site-broker/manufacturer-ca.pem", manufacturer[1].public_bytes(PEM))

    name = {who: f"_{who}-{secrets.token_hex(8)}" for who in ("forwarder", "program", "store")}
    password = {who: secrets.token_urlsafe(24) for who in name}
    home = OUT / "gateway" / GATEWAY
    write(home / "forwarder.pass", password["forwarder"])
    write(home / "forwarder.json", json.dumps({"v": 1, "local": {
        "broker": "unix:/run/site/mqtt.sock", "client_id": name["forwarder"], "username": name["forwarder"],
        "password_file": f"/devices/{GATEWAY}/forwarder.pass"}, "namespaces": {"local_up": "d2c/", "local_down": "c2d/"}}))
    for who in ("program", "store"):
        write(OUT / f"site-{who}/name", name[who])
        write(OUT / f"site-{who}/password", password[who])

    control = "$CONTROL/dynamic-security/v1"
    may = {"forwarder": [("subscribePattern", "d2c/#"), ("publishClientReceive", "d2c/#"), ("publishClientSend", "c2d/#")],
           "program": [("publishClientSend", control), ("publishClientSend", "d2c/site/state"),
                       ("subscribePattern", f"{control}/response"), ("publishClientReceive", f"{control}/response")],
           # Which of these it takes is the cloud's word, and it can get no others.
           "store": [("publishClientSend", "d2c/site/batch"), ("subscribeLiteral", "c2d/site/batch/ack"),
                     ("publishClientReceive", "c2d/site/batch/ack"),
                     *((kind, f"d2c/+/{topic}") for topic in ("telemetry", "event")
                       for kind in ("subscribePattern", "publishClientReceive"))]}

    def client(who: str) -> dict:
        salt, rounds = secrets.token_bytes(12), 101         # of a random password, so few are enough
        hashed = hashlib.pbkdf2_hmac("sha512", password[who].encode(), salt, rounds)
        return {"username": name[who], "password": base64.b64encode(hashed).decode(), "salt": base64.b64encode(salt).decode(),
                "iterations": rounds, "roles": [{"rolename": who}]}
    write(OUT / "site-broker/rules.json", json.dumps({
        "defaultACLAccess": {"publishClientSend": False, "publishClientReceive": False, "subscribe": False, "unsubscribe": True},
        "clients": [client(who) for who in may], "groups": [],
        "roles": [{"rolename": who, "acls": [{"acltype": kind, "topic": topic, "priority": 0, "allow": True}
                                             for kind, topic in acls]} for who, acls in may.items()]}))

    for serial in (*SITE_BOARDS, AT_ITS_DOOR):
        board(OUT / "site-boards", serial, manufacturer)
    write(OUT / "site-boards/gateway-ca.der", gateways[1].public_bytes(ser.Encoding.DER))


def switch_ca() -> None:
    """The first step is the decision, and the rest follows from it: whatever stops this, the next start or another try goes
    on. There is no way back to the first CA, whose key somebody else has."""
    if not (OUT / "ca/done").exists() or not all((OUT / f"second-ca/platform.{f}").exists() for f in ("key", "pem")):
        raise SystemExit("factory: this installation has no second CA. Nothing was changed")
    write(OUT / "ca/switched", "")
    cas_in_use()
    for_the_renewer()
    print("factory: the platform's second CA is in use")


def belong_together(key: bytes, cert: x509.Certificate) -> bool:
    return ser.load_pem_private_key(key, None).public_key() == cert.public_key()


def cas_in_use() -> None:
    """Who the boards shall trust, by the same decision: the CA that is in use and a spare, and never a stolen one. The maker
    puts them in each release (maker.py), and the cloud finds them there again (demo/publish.py)."""
    switched = (OUT / "ca/switched").exists()
    if switched:
        third = OUT / "third-ca/platform.key", OUT / "third-ca/platform.pem"
        if not all(f.exists() for f in third) or not belong_together(
                third[0].read_bytes(), x509.load_pem_x509_certificate(third[1].read_bytes())):
            for f in third:
                f.unlink(missing_ok=True)
            write_pair(third[0].parent, "platform", *new_ca("Demo platform CA 3"))
    platform = [("ca", "in use"), ("second-ca", "spare")]
    if switched:
        platform = [("ca", "stolen"), ("second-ca", "in use"), ("third-ca", "spare")]
    cas = []
    for serves, where, state in [*(("platform", OUT / d / "platform.pem", state) for d, state in platform),
                                 ("gateways", OUT / "ca/gateways.pem", "in use")]:
        cert = x509.load_pem_x509_certificate(where.read_bytes())
        name = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
        cas.append({"name": name, "serves": serves, "state": state, "sha256": cert.fingerprint(hashes.SHA256()).hex(),
                    "pem": cert.public_bytes(PEM).decode()})
    write(OUT / "cas/cas.new", json.dumps(cas), 0o444)      # whole or not at all
    (OUT / "cas/cas.new").replace(OUT / "cas/cas.json")


def for_the_renewer() -> None:
    """The CA that is in use. Also for an installation from before there was a renewer. Its old keys for the broker and the
    worker go: they would be good for a year, and nobody uses them."""
    in_use = OUT / ("second-ca" if (OUT / "ca/switched").exists() else "ca")
    for f in ("key", "pem"):
        write(OUT / f"tls/ca/platform.{f}", (in_use / f"platform.{f}").read_bytes())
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
        if not (OUT / "cas/cas.json").exists():
            raise SystemExit("factory: this installation is from before the boards' CAs were in their firmware. Its keys "
                             "and data don't fit this version: ./demo.sh reset deletes them, then ./demo.sh up")
        cas_in_use()
        if RENEWED:
            for_the_renewer()
        print("factory: this installation has its keys already")
        return
    for d in OWNER:
        (OUT / d).mkdir(parents=True, exist_ok=True)
    for d in OWNER:     # whatever a factory that was stopped half-way left behind
        for f in (OUT / d).iterdir() if (OUT / d).exists() else ():
            shutil.rmtree(f) if f.is_dir() else f.unlink()
    # The gateways have a CA of their own: their site's devices trust it, so no other device can pass for a gateway.
    manufacturer, platform, gateways = (new_ca(f"Demo {of} CA") for of in ("manufacturer", "platform", "gateway"))
    second = new_ca("Demo platform CA 2")
    maker, own, theirs = (c[1].public_bytes(PEM) for c in (manufacturer, platform, gateways))
    write_pair(OUT / "ca", "manufacturer", *manufacturer)
    write_pair(OUT / "ca", "platform", *platform)
    write_pair(OUT / "ca", "gateways", *gateways)
    write_pair(OUT / "second-ca", "platform", *second)

    password = {who: secrets.token_urlsafe(24) for who in ("admin", "worker", "web", "emqx", "publisher")}
    api_secret = secrets.token_urlsafe(24)
    write(OUT / "db/admin-password", password["admin"])

    if not RENEWED:
        key = ec.generate_private_key(ec.SECP256R1())
        write_pair(OUT / "emqx", "broker", key, certificate("emqx", key.public_key(), platform, server=SERVER_NAMES, days=30))
        key = ec.generate_private_key(ec.SECP256R1())
        write_pair(OUT / "worker", "worker", key, certificate("worker", key.public_key(), platform, days=30))
        write(OUT / "emqx/platform-ca.pem", own)
        write(OUT / "worker/platform-ca.pem", own)
    write(OUT / "emqx/manufacturer-ca.pem", maker)
    write(OUT / "emqx/device-cas.pem", maker + theirs)
    write(OUT / "emqx/db-password", password["emqx"])
    # The worker's key for EMQX's API: it may see, end and ban clients, no more.
    write(OUT / "emqx/api-key", f"worker:{api_secret}:administrator:connections,access_control\n")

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
    write(OUT / "model/platform-cas.pem", own + second[1].public_bytes(PEM))
    write(OUT / "model/serial", model)
    boards = [f"FW-{n:04}" for n in range(1, int(os.environ.get("DEMO_BOARDS", "3")) + 1)]
    everyone = [*serials, *boards, model, GATEWAY, *SITE_BOARDS, AT_ITS_DOOR]
    write(OUT / "setup/setup.json", json.dumps({"passwords": password, "operators": operators, "devices": everyone,
                                                "site": {"name": SITE, "gateway": GATEWAY, "devices": SITE_BOARDS}}))
    for serial in serials:
        device(OUT / "devices", serial, manufacturer)
    for serial in boards:
        board(OUT / "boards", serial, manufacturer)
    site(manufacturer, gateways)
    for d in ("devices", "boards", "gateway"):
        for f, ca in (("platform-ca", platform), ("platform-ca-2", second)):
            write(OUT / d / f"{f}.der", ca[1].public_bytes(ser.Encoding.DER))

    for d, uid in OWNER.items():
        for f in ((OUT / d), *(OUT / d).rglob("*")):
            os.chown(f, uid, uid)
    cas_in_use()
    if RENEWED:
        for_the_renewer()
    write(OUT / "ca/done", "")
    print(f"factory: made four CAs, {len(everyone)} devices and new passwords")


if __name__ == "__main__":
    match sys.argv[1:]:
        case []:
            main()
        case ["switch-ca"]:
            switch_ca()
        case _:
            raise SystemExit("factory.py, or factory.py switch-ca")
