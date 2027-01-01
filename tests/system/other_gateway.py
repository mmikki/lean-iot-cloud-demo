"""Another gateway at the site's address (docs/site.md, section 9, test 6): one that is genuine, but not theirs, and a device
that would pass for theirs. test.sh runs this in the place of the site's broker, which is stopped."""

import socket
import ssl
import tempfile
import time
from pathlib import Path

from conftest import CA, authority
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec
from factory import GATEWAY_NAME, certificate


def listener(name, ca):
    key = ec.generate_private_key(ec.SECP256R1())
    cert = certificate("GW-0002", key.public_key(), authority(ca), server=(name,), client=True)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "c").write_bytes(cert.public_bytes(ser.Encoding.PEM))
        (Path(d) / "k").write_bytes(key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))
        tls.load_cert_chain(f"{d}/c", f"{d}/k")
    tls.verify_mode = ssl.CERT_REQUIRED
    tls.load_verify_locations(CA / "manufacturer.pem")
    return tls


def visits(name, enough, ca="gateways", longest=100, addresses=None):
    """What each visitor said to a gateway of this name: its first message, or why there was none. In `addresses`, if given,
    where each came from."""
    said, end = [], time.monotonic() + longest
    with socket.create_server(("0.0.0.0", 8883)) as s:
        s.settimeout(2)
        while time.monotonic() < end and not enough(said):
            try:
                c, where = s.accept()
            except TimeoutError:
                continue
            c.settimeout(5)
            if addresses is not None:
                addresses.append(where[0])
            try:
                with listener(name, ca).wrap_socket(c, server_side=True) as t:
                    said.append((t.getpeercert()["subject"][0][0][1], t.recv(1)))
            except (ssl.SSLError, ConnectionError) as e:
                said.append((None, getattr(e, "reason", None) or type(e).__name__))
    return said


def test_the_boards_say_nothing_to_another_gateway():
    for name, ca in (("gw-0002.gw.demo.internal", "gateways"), (GATEWAY_NAME, "manufacturer")):
        said = visits(name, lambda s: len(s) >= 3, ca)
        assert len(said) >= 3 and all(b != b"\x10" for _, b in said), (name, ca, said)
    # They were there, and would have spoken: with the right name, each sends its CONNECT.
    said = visits(GATEWAY_NAME, lambda s: {n for n, b in s if b == b"\x10"} >= {"FW-0101", "FW-0102", "FW-0103"})
    assert {n for n, b in said if b == b"\x10"} >= {"FW-0101", "FW-0102", "FW-0103"}, said
