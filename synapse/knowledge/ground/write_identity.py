"""The certificate a provider's ingest writes present: its own folder (tls.crt, tls.key, ca.crt), never the one reads use. A provider can then
allow writes from one identity and reads from another (contract v0.3: the ingest SAN list and the read SAN list may not share an identity)."""
from pathlib import Path

FILES = ("tls.crt", "tls.key", "ca.crt")


def check(write_dir: str, read_dir: str | None) -> Path:
    """The write folder, or a ValueError (a fixed sentence, no path contents) when it is incomplete or is the read identity."""
    w = Path(write_dir)
    for name in FILES:
        if not (w / name).is_file():
            raise ValueError(f"write_tls_dir has no {name}")
    if read_dir:
        r = Path(read_dir)
        same = w.resolve() == r.resolve() or any((w / n).read_bytes() == (r / n).read_bytes() for n in ("tls.crt", "tls.key") if (r / n).is_file())
        if same:
            raise ValueError("write_tls_dir holds the same certificate or key as the read identity (TLS_CLIENT_DIR): writes need their own")
    return w
