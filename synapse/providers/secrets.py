"""Key files: read once at start-up, never held in a type that prints.

The ownership check needs the in-container st_uid to equal the process euid. On the compose
bind mounts the file shows as owned by the container uid (1000). The pre-deploy gate measures
this with a throwaway container using the same bind."""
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


def _read_checked(path: str, entry: str) -> bytes:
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
        if st.st_uid != os.geteuid():
            raise refuse("is not owned by the running user")
        if st.st_size == 0 or st.st_size > MAX_SECRET_BYTES:
            raise refuse(f"must be 1 to {MAX_SECRET_BYTES} bytes")
        data = os.read(fd, MAX_SECRET_BYTES + 1)
        if len(data) > MAX_SECRET_BYTES:  # the file grew after fstat
            raise refuse(f"must be 1 to {MAX_SECRET_BYTES} bytes")
        return data
    finally:
        os.close(fd)


def read_secret_bytes(path: str, *, entry: str) -> bytes:
    """The exact file bytes (no decode, no strip), 1 to 4096 bytes, same checks as read_secret_file.
    The return is a plain bytes: the caller keeps it out of logs and error text."""
    return _read_checked(path, entry)


def read_secret_file(path: str, *, entry: str) -> Redacted:
    """Refuses a missing, empty, oversize, symlinked or non-regular file, one a group or other can access,
    one not owned by the running user, or one that is not valid UTF-8 text.
    The error names the entry and the path, never the content."""
    data = _read_checked(path, entry)
    try:
        value = data.decode("utf-8").strip()
        err = None
    except UnicodeDecodeError:
        err = "is not valid UTF-8 text; use read_secret_bytes"
    if err:  # raised outside the except block so no __context__ keeps the raw bytes
        raise SecretFileError(f"entry {entry}: key file {path}: {err}", err)
    if not value:
        why = "is empty"
        raise SecretFileError(f"entry {entry}: key file {path}: {why}", why)
    return Redacted(value)
