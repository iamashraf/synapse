"""Identity folders on disk: tls.key, tls.crt, ca.crt (the key names of a cert-manager Secret), owner-only, replaced atomically."""
import os
import secrets
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from cryptography import x509

from synapse.pki.spec import LEAF_RENEW_BEFORE

if TYPE_CHECKING:
    from synapse.pki.local_ca import Issued


def make_private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)


def atomic_write(path: Path, data: bytes) -> None:
    """A temp file created O_EXCL 0600 beside the target, then renamed over it: no reader sees a partial file."""
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def write_identity(live: Path, folder: str, issued: "Issued", trust_extra: bytes | None = None) -> None:
    """Key first, then certificate, then CA bundle; a reader that sees the new key with the old certificate refuses the pair."""
    make_private_dir(live)
    d = live / folder
    make_private_dir(d)
    atomic_write(d / "tls.key", issued.key_pem)
    atomic_write(d / "tls.crt", issued.cert_pem)
    atomic_write(d / "ca.crt", issued.ca_pem)
    if trust_extra is not None:
        atomic_write(d / "trust.pem", trust_extra + issued.ca_pem)


def _leaf(live: Path, folder: str) -> x509.Certificate | None:
    try:
        return x509.load_pem_x509_certificate((live / folder / "tls.crt").read_bytes())
    except (OSError, ValueError):
        return None


def uri_sans(cert_file: Path) -> list[str]:
    """The URI names in a PEM certificate file's subject alternative name; empty when the file is not a certificate or has none."""
    try:
        cert = x509.load_pem_x509_certificate(cert_file.read_bytes())
        return cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.UniformResourceIdentifier)
    except (ValueError, x509.ExtensionNotFound):
        return []


def expiry(live: Path) -> dict[str, datetime]:
    """Folder name to the leaf's NotAfter, for every folder that holds a readable certificate."""
    out = {}
    for d in sorted(live.iterdir()) if live.is_dir() else []:
        if (cert := _leaf(live, d.name)) is not None:
            out[d.name] = cert.not_valid_after_utc
    return out


def needs_renewal(live: Path, folder: str, now: datetime) -> bool:
    cert = _leaf(live, folder)
    return cert is None or cert.not_valid_after_utc - now < LEAF_RENEW_BEFORE


def issuer_key_id(live: Path, folder: str) -> bytes | None:
    """The AuthorityKeyIdentifier of the folder's leaf: which CA key signed it."""
    cert = _leaf(live, folder)
    if cert is None:
        return None
    try:
        return cert.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier).value.key_identifier
    except x509.ExtensionNotFound:
        return None
