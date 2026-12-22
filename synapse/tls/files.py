"""Build TLS contexts from an identity folder (tls.crt, tls.key, ca.crt). Standard library only."""
import ssl
import time
from pathlib import Path

from synapse.tls.certdates import validity
from synapse.tls.identity import peer_identity

FILES = ("tls.crt", "tls.key", "ca.crt")


class TlsFolder:
    """A folder in the cert-manager Secret layout. `fingerprint` changes when any of the three files is replaced."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def fingerprint(self) -> tuple:
        out = []
        for name in FILES:
            try:
                st = (self.path / name).stat()
                out.append((st.st_mtime_ns, st.st_size))
            except OSError:
                out.append(None)
        return tuple(out)


def _check_files(folder: Path) -> None:
    for name in FILES:
        try:
            with open(folder / name, "rb") as f:
                f.read(1)
        except OSError:
            raise ValueError(f"TLS folder {folder} is missing or cannot read {name}") from None


def _check_validity(folder: Path) -> None:
    """Refuse a certificate that is expired or not yet valid, which every peer would refuse anyway."""
    try:
        start, end = validity((folder / "tls.crt").read_bytes())
    except (ValueError, OSError):
        raise ValueError(f"TLS folder {folder} has a certificate that cannot be read") from None
    now = time.time()
    if now >= end:
        raise ValueError(f"TLS folder {folder} has an expired certificate")
    if now < start:
        raise ValueError(f"TLS folder {folder} has a certificate that is not valid yet")


def _load_folder(ctx: ssl.SSLContext, folder: Path) -> None:
    folder = Path(folder)
    _check_files(folder)
    try:
        ctx.load_cert_chain(folder / "tls.crt", folder / "tls.key")
        ctx.load_verify_locations(cafile=str(folder / "ca.crt"))
    except (ssl.SSLError, OSError):
        raise ValueError(f"TLS folder {folder} has a certificate, key or CA file that is unreadable or does not match") from None
    _check_validity(folder)


def server_context(folder: Path, *, require_client_cert: bool) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    _load_folder(ctx, folder)
    ctx.verify_mode = ssl.CERT_REQUIRED if require_client_cert else ssl.CERT_NONE
    return ctx


def _pin(ctx: ssl.SSLContext, peer: str) -> None:
    """Fail the handshake unless the server's SPIFFE name is `peer`: the CA signs many servers, and the host name alone does not tell them apart."""
    class Obj(ssl.SSLObject):
        def do_handshake(self) -> None:
            super().do_handshake()
            if peer_identity(self.getpeercert()) != peer:
                raise ssl.SSLCertVerificationError(f"the server is not the {peer} identity")

    ctx.sslobject_class = Obj  # the async clients (httpcore over anyio) wrap a memory BIO


def client_context(folder: Path, *, trust: Path | None = None, peer: str | None = None) -> ssl.SSLContext:
    """A client that presents the folder's certificate and trusts `trust` (default: the folder's ca.crt). Host names are checked.
    `peer`: also require this SPIFFE name on the server (async clients only)."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    _load_folder(ctx, folder)
    if trust is not None:
        ctx.load_verify_locations(cafile=str(trust))
    if peer is not None:
        _pin(ctx, peer)
    return ctx


def public_context() -> ssl.SSLContext:
    """Public CAs only (certifi), for calls that leave the machine."""
    import certifi
    return ssl.create_default_context(cafile=certifi.where())
