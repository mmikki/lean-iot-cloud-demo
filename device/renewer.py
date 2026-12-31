"""Gives the broker and the worker new certificates, each time with a new key. FOR DEMONSTRATION ONLY: a real CA's key is
in an HSM.

The devices don't check whether the server's certificate is revoked (the client's cloud guide, section 2). So whoever has
the broker's key can pose as the cloud until the certificate expires: 30 days here, renewed after 20.

    renewer.py          looks every hour, and renews what is due
    renewer.py once     looks now
    renewer.py now      renews both now: after a theft, ./demo.sh renew

It also tells the two whom to trust, each other's CA, in ca.pem beside the certificate. After ./demo.sh switch-ca it finds the
platform's second CA here in place of the first (factory.py), and makes both anew by itself.

This holds the platform's CA key, and whoever has that can be the broker or the worker. So its container has no network, no
rights, and nothing else to read. The worker sees whether the broker serves the new certificate (demo/certificates.py)."""

import datetime as dt
import logging
import os
import signal
import sys
import threading
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec
from factory import OWNER, PEM, SERVER_NAMES, certificate

ROOT = Path(os.environ.get("RENEWER_ROOT", "/tls"))
LIFE = int(os.environ.get("CERT_DAYS", "30"))
DUE = dt.timedelta(days=LIFE / 3)       # so much is left when it is renewed
LOOK_S = 3600
# Who it is for: its name, as a server's its names, and the group that may read it.
FOR = {"broker": ("emqx", SERVER_NAMES, OWNER["emqx"]), "worker": ("worker", (), OWNER["worker"])}
log = logging.getLogger("renewer")


def authority():
    key = ser.load_pem_private_key((ROOT / "ca/platform.key").read_bytes(), None)
    cert = x509.load_pem_x509_certificate((ROOT / "ca/platform.pem").read_bytes())
    if key.public_key() != cert.public_key():       # in the middle of a switch
        raise ValueError("the CA's key and its certificate don't belong together")
    return key, cert


def due(who: str, ca: x509.Certificate) -> str | None:
    """Why it must be renewed, if it must."""
    try:
        cert = x509.load_pem_x509_certificate((ROOT / who / f"{who}.pem").read_bytes())
        cert.verify_directly_issued_by(ca)
    except FileNotFoundError:
        return "there is none"
    except Exception as e:
        return f"it is no good: {type(e).__name__}"
    left = cert.not_valid_after_utc - dt.datetime.now(dt.UTC)
    return f"{left.days} days left" if left < DUE else None


def renew(who: str, issuer) -> None:
    """The key and its certificate in one file: nobody reads two that don't belong together."""
    name, server, _ = FOR[who]
    key = ec.generate_private_key(ec.SECP256R1())
    cert = certificate(name, key.public_key(), issuer, server=server, days=LIFE)
    put(who, f"{who}.pem", cert.public_bytes(PEM) + key.private_bytes(PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))


def trust(who: str, ca: x509.Certificate) -> None:
    file, now = ROOT / who / "ca.pem", ca.public_bytes(PEM)
    if not file.exists() or file.read_bytes() != now:
        put(who, file.name, now)
        log.warning("the %s trusts another CA from its next start", who)


def put(who: str, name: str, content: bytes) -> None:
    """In the old one's place in one step."""
    new = ROOT / who / f".new-{os.getpid()}"
    try:
        with open(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400), "wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.chown(new, -1, FOR[who][2])        # allowed without any right, as the renewer is in it
        new.chmod(0o440)
        new.rename(ROOT / who / name)
    finally:
        new.unlink(missing_ok=True)


def look(always: bool = False) -> bool:
    """Each by itself: that one fails doesn't keep the other old."""
    well = True
    for who in FOR:
        try:
            issuer = authority()
            trust(who, issuer[1])
            why = "asked for" if always else due(who, issuer[1])
            if why:
                renew(who, issuer)
                log.warning("a new certificate for the %s, for %d days: %s", who, LIFE, why)
        except Exception:
            well = False
            log.exception("no new certificate for the %s", who)
    return well


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    if sys.argv[1:] in (["once"], ["now"]):
        return 0 if look(sys.argv[1] == "now") else 1
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())
    while not stopping.is_set():
        look()
        stopping.wait(LOOK_S)
    return 0


if __name__ == "__main__":
    sys.exit(main())
