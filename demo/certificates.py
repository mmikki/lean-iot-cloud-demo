"""The worker's look at the certificates: does the broker serve one that has long enough to live? The renewer makes them
(device/renewer.py), and can't tell anybody: it has no network. An expired one keeps every device away."""

from __future__ import annotations

import datetime as dt
import logging
import os
import socket
import ssl
from pathlib import Path

from cryptography import x509
from psycopg import Connection

from .handlers import alarm
from .quiet import over

log = logging.getLogger("certificates")
LATE_S = int(os.environ.get("CERT_LATE_S", str(9 * 86400)))     # renewed with 10 days left: a day late
CLOUD = "*"         # the alarm's serial number, which no device can have
KIND = "certificate"
EXPIRED = 10        # OpenSSL's X509_V_ERR_CERT_HAS_EXPIRED


class Certificates:
    def __init__(self, own: Path, ca: Path, address: tuple[str, int]):
        self.own, self.address = own, address
        self.tls = ssl.create_default_context(cafile=str(ca))
        self.tls.load_cert_chain(own)

    def take_the_new(self) -> None:
        """For the next connection. The one that is up goes on."""
        try:
            self.tls.load_cert_chain(self.own)
        except (OSError, ssl.SSLError) as e:
            log.error("the worker's certificate can't be read: %s", e)

    def look(self, db: Connection) -> bool:
        """False: the broker doesn't answer, which isn't about certificates. Look again soon."""
        late = []
        try:
            left = self._left(self._served())
        except ssl.SSLCertVerificationError as e:
            late.append("the broker's certificate has expired: no device can connect" if e.verify_code == EXPIRED
                        else f"the broker's certificate is refused, and the devices refuse it too: {e.verify_message}")
        except OSError as e:
            log.warning("the broker doesn't show its certificate: %s", type(e).__name__)
            return False
        else:
            late += self._late("broker", left)
        late += self._late("worker", self._left(x509.load_pem_x509_certificate(self.own.read_bytes())))
        with db.transaction():
            if late:
                alarm(db, CLOUD, KIND, "; ".join(late) + ". See ./demo.sh logs renewer, then ./demo.sh renew")
            else:
                over(db, [CLOUD], KIND, "renewed")
        return True

    def _served(self) -> x509.Certificate:
        with socket.create_connection(self.address, timeout=3) as s, \
                self.tls.wrap_socket(s, server_hostname=self.address[0]) as t:
            return x509.load_der_x509_certificate(t.getpeercert(binary_form=True))

    @staticmethod
    def _left(cert: x509.Certificate) -> float:
        return (cert.not_valid_after_utc - dt.datetime.now(dt.UTC)).total_seconds()

    @staticmethod
    def _late(whose: str, left: float) -> list[str]:
        if left > LATE_S:
            return []
        return [f"the {whose}'s certificate " + ("has expired" if left < 0 else f"expires in {left / 86400:.1f} days")
                + ", and should have been renewed"]
