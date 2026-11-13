"""Build TLS contexts from an identity folder (tls.crt, tls.key, ca.crt). Standard library only."""
import ssl
import time
from pathlib import Path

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
        info = ssl._ssl._test_decode_cert(str(folder / "tls.crt"))  # the only stdlib way to read a validity date
        start, end = ssl.cert_time_to_seconds(info["notBefore"]), ssl.cert_time_to_seconds(info["notAfter"])
    except (ssl.SSLError, ValueError, KeyError, OSError):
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


def client_context(folder: Path, *, trust: Path | None = None) -> ssl.SSLContext:
    """A client that presents the folder's certificate and trusts `trust` (default: the folder's ca.crt). Host names are checked."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    _load_folder(ctx, folder)
    if trust is not None:
        ctx.load_verify_locations(cafile=str(trust))
    return ctx


def public_context() -> ssl.SSLContext:
    """Public CAs only (certifi), for calls that leave the machine."""
    import certifi
    return ssl.create_default_context(cafile=certifi.where())
