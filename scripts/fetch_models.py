"""Download each manifest [[file]] that has a url, verify its SHA-256, and move it into place."""
import sys
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # run as a script
from scripts.verify_manifest import ROOT, load, sha256_of

TIMEOUT = 60
MAX_BYTES = 1 << 30


def _opener(allow_loopback: bool) -> urllib.request.OpenerDirector:
    def ok(url: str) -> bool:
        u = urllib.parse.urlsplit(url)
        return u.scheme == "https" or (allow_loopback and u.scheme == "http" and u.hostname == "127.0.0.1")

    class Redirects(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if not ok(newurl):
                raise ValueError("refusing redirect to a non-https url")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    return urllib.request.build_opener(Redirects)


def fetch(entry: dict, allow_loopback: bool = False, max_bytes: int = MAX_BYTES, root: Path = ROOT) -> bool:
    """Fetch one entry; return False if it was already present and correct. Raises ValueError on a bad URL, path, size or checksum."""
    url = urllib.parse.urlsplit(entry["url"])
    if not (url.scheme == "https" or (allow_loopback and url.scheme == "http" and url.hostname == "127.0.0.1")):
        raise ValueError(f"refusing non-https url for {entry['name']}")
    dest = (root / Path(entry["path"]).expanduser()).resolve()
    if not dest.is_relative_to(root.resolve()):
        raise ValueError(f"refusing path outside the repository: {entry['name']}")
    if dest.is_file() and sha256_of(dest) == entry["sha256"]:
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    try:
        with _opener(allow_loopback).open(entry["url"], timeout=TIMEOUT) as r, open(part, "wb") as f:
            size = 0
            while chunk := r.read(1 << 20):
                size += len(chunk)
                if size > max_bytes:
                    raise ValueError(f"download too large: {entry['name']}")
                f.write(chunk)
        if sha256_of(part) != entry["sha256"]:
            raise ValueError(f"sha256 mismatch: {entry['name']}")
        part.replace(dest)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    return True


def _limits(entry: dict) -> dict:
    if "max_bytes" not in entry:
        return {}
    n = entry["max_bytes"]
    if type(n) is not int or n < 1:
        raise ValueError(f"max_bytes must be a positive integer: {entry['name']}")
    return {"max_bytes": n}


def main() -> int:
    with_optional = "--with-optional" in sys.argv[1:]
    for e in load().get("file", []):
        if e.get("url") and (with_optional or not e.get("optional")):
            try:
                print(f"{'fetched' if fetch(e, **_limits(e)) else 'present'}: {e['name']}")
            except (ValueError, OSError) as err:
                print(f"failed: {e['name']}: {err}")
                return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
