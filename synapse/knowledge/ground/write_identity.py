"""The certificate a provider's ingest writes present: its own folder (tls.crt, tls.key, ca.crt), never the one reads use. A provider can then
allow writes from one identity and reads from another (contract v0.3: the ingest SAN list and the read SAN list may not share an identity)."""
import stat
from pathlib import Path

from cryptography import x509

from synapse.pki.spec import spiffe_id

FILES = ("tls.crt", "tls.key", "ca.crt")
IDENTITY = spiffe_id("knowledge-ingest")


def _uris(cert_file: Path) -> list[str]:
    try:
        cert = x509.load_pem_x509_certificate(cert_file.read_bytes())
        return cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.UniformResourceIdentifier)
    except (ValueError, x509.ExtensionNotFound):
        return []


def check(write_dir: str, read_dir: str | None) -> Path:
    """The write folder, or a ValueError (a fixed sentence, never file contents) when it is incomplete, is the read identity, is not the
    knowledge-ingest identity, or has a key other users can read."""
    w = Path(write_dir)
    for name in FILES:
        if not (w / name).is_file():
            raise ValueError(f"write_tls_dir has no {name}")
    if read_dir:
        r = Path(read_dir)
        same = w.resolve() == r.resolve() or any((w / n).read_bytes() == (r / n).read_bytes() for n in ("tls.crt", "tls.key") if (r / n).is_file())
        if same:
            raise ValueError("write_tls_dir holds the same certificate or key as the read identity (TLS_CLIENT_DIR): writes need their own")
    if _uris(w / "tls.crt") != [IDENTITY]:   # an older read certificate, or any other identity, would show the provider the wrong name
        raise ValueError(f"the certificate in write_tls_dir is not the {IDENTITY} identity")
    if stat.S_IMODE((w / "tls.key").stat().st_mode) & 0o077:
        raise ValueError("tls.key in write_tls_dir must be readable by its owner only (mode 600)")
    return w
