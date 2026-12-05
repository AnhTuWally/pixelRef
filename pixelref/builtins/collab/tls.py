"""A throwaway TLS certificate for the manager's app (made with ``cryptography``, no Qt).

Each time an app starts managing a shared board it makes a new key and self-signed
certificate. RSA-2048: every TLS library Qt may use takes it as a server key (Windows'
Schannel refused the elliptic-curve key it had before). Nobody needs to trust a certificate authority: the SHA-256 fingerprint is written
in the lock file and in share codes, and joiners accept exactly that certificate.
"""

from __future__ import annotations

import datetime
import hashlib
from dataclasses import dataclass


@dataclass(frozen=True)
class Credentials:
    certificate_pem: bytes
    key_pem: bytes
    fingerprint: str  # SHA-256 of the DER certificate, hex


def make_credentials(common_name: str = "pixelRef shared board") -> Credentials:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=7))
        .sign(key, hashes.SHA256())
    )
    der = certificate.public_bytes(serialization.Encoding.DER)
    return Credentials(
        certificate_pem=certificate.public_bytes(serialization.Encoding.PEM),
        key_pem=key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                  serialization.NoEncryption()),
        fingerprint=hashlib.sha256(der).hexdigest(),
    )


def fingerprint_of_der(der: bytes) -> str:
    return hashlib.sha256(der).hexdigest()
