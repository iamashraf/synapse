"""LiveKit's WebTransport (QUIC) certificate for STACK_QUIC=1: self-signed ECDSA P-256, pinned by the call page's certHash.

Chrome refuses a locally added CA for QUIC (QUIC_TLS_CERTIFICATE_UNKNOWN, checked 2026-12-09), so the local PKI's leaf cannot serve
WebTransport. serverCertificateHashes takes only ECDSA certificates valid for at most 14 days; this one is valid for 13.
Usage: .venv/bin/python scripts/wt_cert.py <dir> [--renew]   prints the DER's sha-256 hex, writing <dir>/tls.key and tls.crt when absent
(or, with --renew, due). `<dir> --days` writes nothing: it prints the whole days left (negative when expired), exit 1 when there is no certificate. LiveKit reads the pair only at start and callstate pins the hash when created, so only a command that recreates both may renew.
"""
import hashlib
import ipaddress
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # run as a script
from synapse.pki.store import atomic_write, make_private_dir  # noqa: E402

LIFETIME = timedelta(days=13)
RENEW_BEFORE = timedelta(days=3)  # a --renew inside this window issues a new pair


def issue(d: Path, now: datetime) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "livekit-webtransport")])
    san = x509.SubjectAlternativeName([x509.DNSName("call.localhost"), x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + LIFETIME)
            .add_extension(san, critical=False).sign(key, hashes.SHA256()))
    make_private_dir(d)
    atomic_write(d / "tls.key", key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    atomic_write(d / "tls.crt", cert.public_bytes(serialization.Encoding.PEM))


def expiry(d: Path) -> datetime | None:
    """When <d>/tls.crt expires, or None when it is missing or unreadable."""
    try:
        return x509.load_pem_x509_certificate((d / "tls.crt").read_bytes()).not_valid_after_utc
    except (OSError, ValueError):
        return None


def ensure(d: Path, now: datetime, renew: bool = False) -> str:
    """The pinned hash of <d>/tls.crt, issuing a new pair first when the pair is unusable (missing or unreadable file, a key that
    does not match the certificate, an expired certificate) or, with renew, due."""
    try:
        cert = x509.load_pem_x509_certificate((d / "tls.crt").read_bytes())
        key = serialization.load_pem_private_key((d / "tls.key").read_bytes(), None)
        pub = serialization.PublicFormat.SubjectPublicKeyInfo
        due = (cert.not_valid_after_utc <= now or (renew and cert.not_valid_after_utc - now < RENEW_BEFORE)
               or key.public_key().public_bytes(serialization.Encoding.DER, pub) != cert.public_key().public_bytes(serialization.Encoding.DER, pub))
    except (OSError, ValueError):
        due = True
    if due:
        issue(d, now)
        cert = x509.load_pem_x509_certificate((d / "tls.crt").read_bytes())
    return hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3) or sys.argv[2:] not in ([], ["--renew"], ["--days"]):
        sys.exit("usage: wt_cert.py <dir> [--renew | --days]")
    if sys.argv[2:] == ["--days"]:
        end = expiry(Path(sys.argv[1]))
        if end is None:
            sys.exit(1)
        print((end - datetime.now(timezone.utc)).days)
        sys.exit(0)
    print(ensure(Path(sys.argv[1]), datetime.now(timezone.utc), renew=sys.argv[2:] == ["--renew"]))
