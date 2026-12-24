"""Throwaway keys for the experiments: two CAs, the broker's, the worker's,
and devices, two of them with names meant to fool the broker."""
import datetime as dt
import sys
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

out = Path(sys.argv[1])
now = dt.datetime.now(dt.UTC)


def make(name, issuer=None, ca=False, dns=(), file=None):
    key = ec.generate_private_key(ec.SECP256R1())
    names = [x509.NameAttribute(NameOID.COMMON_NAME, name)]
    if name != "#":     # a PrintableString can't hold it; the broker reads the common name
        names.append(x509.NameAttribute(NameOID.SERIAL_NUMBER, name))
    subject = x509.Name(names)
    b = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer[1].subject if issuer else subject)
         .public_key(key.public_key()).serial_number(x509.random_serial_number())
         .not_valid_before(now - dt.timedelta(hours=1)).not_valid_after(now + dt.timedelta(days=30))
         .add_extension(x509.BasicConstraints(ca, None), True))
    if dns:
        b = b.add_extension(x509.SubjectAlternativeName([x509.DNSName(d) for d in dns]), False)
    cert = b.sign(issuer[0] if issuer else key, hashes.SHA256())
    f = file or name
    (out / f"{f}.pem").write_bytes(cert.public_bytes(ser.Encoding.PEM))
    (out / f"{f}.key").write_bytes(key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))
    (out / f"{f}.key").chmod(0o644)     # throwaway, and EMQX runs as another user
    return key, cert


manufacturer = make("Demo manufacturer CA", ca=True, file="manufacturer-ca")
platform = make("Demo platform CA", ca=True, file="platform-ca")
make("emqx", platform, dns=["emqx"], file="broker")
make("worker", platform, file="backend-worker")
make("intruder", platform, file="backend-intruder")
for s in ("SN-1", "SN-2", "SN-3", "worker"):
    make(s, manufacturer, file=f"device-{s}")
make("#", manufacturer, file="device-hash")
