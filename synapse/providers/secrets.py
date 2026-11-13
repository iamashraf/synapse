"""Key files: read once at start-up, never held in a type that prints."""
import hmac
import os
import stat

from synapse.providers.config import ConfigError

MAX_SECRET_BYTES = 4096


class SecretFileError(ConfigError):
    def __init__(self, message: str, why: str):
        super().__init__(message)
        self.why = why  # the reason alone, for a caller that words its own message


class Redacted:
    """A secret value. Every way of printing or pickling it hides it; reveal() is the one way out."""
    __slots__ = ("_v",)

    def __init__(self, value: str):
        self._v = value

    def reveal(self) -> str:
        return self._v

    def __repr__(self) -> str:
        return "Redacted(***)"

    __str__ = __repr__

    def __format__(self, spec: str) -> str:
        return "Redacted(***)"

    def __reduce__(self):
        raise TypeError("a secret is not pickled")

    def __eq__(self, other) -> bool:
        if not isinstance(other, Redacted):
            return NotImplemented
        return hmac.compare_digest(self._v.encode(), other._v.encode())

    __hash__ = None  # type: ignore[assignment]


def read_secret_file(path: str, *, entry: str) -> Redacted:
    """Refuses a missing, empty, oversize, symlinked or non-regular file, or one a group or other can access.
    The error names the entry and the path, never the content."""
    def refuse(why: str) -> SecretFileError:
        return SecretFileError(f"entry {entry}: key file {path}: {why}", why)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)  # NOFOLLOW: a symlink is refused, not read
    except OSError as e:
        raise refuse("is a symlink" if e.errno in (40, 62) else "cannot be opened") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise refuse("is not a regular file")
        if st.st_mode & 0o077:
            raise refuse(f"mode {st.st_mode & 0o777:o} lets group or other read it; use 600")
        if st.st_size == 0 or st.st_size > MAX_SECRET_BYTES:
            raise refuse(f"must be 1 to {MAX_SECRET_BYTES} bytes")
        data = os.read(fd, MAX_SECRET_BYTES + 1)
    finally:
        os.close(fd)
    value = data.decode("utf-8", errors="replace").strip()
    if not value:
        raise refuse("is empty")
    return Redacted(value)
