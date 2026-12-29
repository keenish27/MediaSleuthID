"""The certificate for the app's own https. Nobody vouches for it, so each browser asks once whether to go on."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, load_pem_private_key
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from .keys import save_secret

LASTS = timedelta(days=820)  # Apple refuses more than 825
RENEW_BEFORE = timedelta(days=365)  # it is only looked at when the app starts


def ready(file: Path, now: datetime | None = None) -> Path:
    """A file with the certificate and its key. Makes a new one if there is none that can be used."""
    now = now or datetime.now(UTC)
    try:
        if not _usable(file, now):
            save_secret(file, _made(now))
    except OSError as error:
        raise SystemExit(f"The certificate at {file} can't be read or made: {error.strerror}") from None
    return file


def _usable(file: Path, now: datetime) -> bool:
    try:
        content = file.read_bytes()
        found, key = x509.load_pem_x509_certificate(content), load_pem_private_key(content, None)
    except FileNotFoundError, ValueError, TypeError:
        return False
    return found.public_key() == key.public_key() and found.not_valid_after_utc - now > RENEW_BEFORE


def _made(now: datetime) -> bytes:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "MediaSleuthID")])
    signed = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
              .serial_number(x509.random_serial_number())
              .not_valid_before(now - timedelta(days=1)).not_valid_after(now + LASTS)
              .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
              .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
              .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
              .sign(key, SHA256()))
    return signed.public_bytes(Encoding.PEM) + key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
