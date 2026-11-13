"""The audit key ring: one 32-byte key per file (k0001.key, k0002.key, ...), owner-only. Key bytes are never logged,
printed or put in an error message."""
import os
import re
from pathlib import Path

KEY_LEN = 32
_NAME = re.compile(r"^(k[0-9]{4})\.key$")


class KeyRing:
    def __init__(self, dir: Path):
        self.dir = Path(dir)
        self._keys: dict[str, bytes] = {}
        self.reload()

    def reload(self) -> None:
        """Re-read the folder (after keygen, for rotation)."""
        d = self.dir
        if not d.is_dir():
            raise ValueError(f"audit key folder {d} is missing")
        keys = {}
        for p in sorted(d.iterdir()):
            if not (m := _NAME.match(p.name)):
                continue
            if p.stat().st_mode & 0o077:
                raise ValueError(f"audit key folder {d}: {p.name} is readable by group or other")
            data = p.read_bytes()
            if len(data) != KEY_LEN:
                raise ValueError(f"audit key folder {d}: {p.name} has the wrong length")
            keys[m.group(1)] = data
        if not keys:
            raise ValueError(f"audit key folder {d} holds no key")
        self._keys = keys

    @property
    def current_kid(self) -> str:
        return max(self._keys)

    def kids(self) -> list[str]:
        return sorted(self._keys)

    def key(self, kid: str) -> bytes:
        try:
            return self._keys[kid]
        except KeyError:
            raise ValueError(f"audit key folder {self.dir} has no key {kid}") from None


def keygen(dir: Path, *, if_absent: bool = False) -> str:
    """Create the next key file (owner-only, never overwriting). With if_absent, do nothing when a key exists."""
    dir = Path(dir)
    dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(dir, 0o700)
    nums = [int(m.group(1)[1:]) for p in dir.iterdir() if (m := _NAME.match(p.name))]
    if nums and if_absent:
        return f"k{max(nums):04d}"
    kid = f"k{max(nums, default=0) + 1:04d}"
    fd = os.open(dir / f"{kid}.key", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, os.urandom(KEY_LEN))
        os.fsync(fd)
    finally:
        os.close(fd)
    return kid
