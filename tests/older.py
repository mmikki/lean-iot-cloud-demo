"""What the factory made before there was a renewer: test.sh, in the factory's own image."""

from cryptography import x509
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec
from factory import OUT, certificate, write_pair

issuer = (ser.load_pem_private_key((OUT / "ca/platform.key").read_bytes(), None),
          x509.load_pem_x509_certificate((OUT / "ca/platform.pem").read_bytes()))
for where, name, cn, server in (("emqx", "broker", "emqx", ["emqx", "emqx.internal"]), ("worker", "worker", "worker", ())):
    key = ec.generate_private_key(ec.SECP256R1())
    write_pair(OUT / where, name, key, certificate(cn, key.public_key(), issuer, server=server, days=365))
