"""Download each manifest [[file]] that has a url, verify its SHA-256, and move it into place."""
import sys
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # run as a script
from scripts.verify_manifest import _path, load, sha256_of

TIMEOUT = 60


def fetch(entry: dict, allow_loopback: bool = False) -> bool:
    """Fetch one entry; return False if it was already present and correct. Raises ValueError on a bad URL or checksum."""
    url = urllib.parse.urlsplit(entry["url"])
    if not (url.scheme == "https" or (allow_loopback and url.scheme == "http" and url.hostname == "127.0.0.1")):
        raise ValueError(f"refusing non-https url for {entry['name']}")
    dest = _path(entry)
    if dest.is_file() and sha256_of(dest) == entry["sha256"]:
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    try:
        with urllib.request.urlopen(entry["url"], timeout=TIMEOUT) as r, open(part, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
        if sha256_of(part) != entry["sha256"]:
            raise ValueError(f"sha256 mismatch: {entry['name']}")
        part.replace(dest)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    return True


def main() -> int:
    for e in load().get("file", []):
        if e.get("url"):
            try:
                print(f"{'fetched' if fetch(e) else 'present'}: {e['name']}")
            except (ValueError, OSError) as err:
                print(f"failed: {e['name']}: {err}")
                return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
