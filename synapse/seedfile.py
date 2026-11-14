"""The demo credentials file: `[section]` blocks of `kind<TAB>name<TAB>secret` lines, shared by the console and call-state seeds.

It is the only copy of the demo secrets, so every path here is strict: an existing file is opened only when it is a
regular, non-symlink file owned by this user with mode exactly 0600; a missing one is created 0600 with O_EXCL. A write
holds an exclusive lock and rewrites the file in place (a single-file bind mount cannot be renamed over). Other
sections stay byte-identical. Nothing here prints or logs, and errors name neither content nor path.
"""
import fcntl
import os
import re
import stat
from pathlib import Path

_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_HEADER = re.compile(r"\[([^\]\n]*)\]\n?")


class SeedFileError(Exception):
    pass


def _check_fd(fd: int) -> None:
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o600:
        raise SeedFileError("the seed file must be a regular file you own with mode 0600")


def _open(path: Path, create: bool) -> int:
    """An fd on the file, validated; created 0600 when absent (and `create`)."""
    path = Path(path)
    try:
        os.lstat(path)
        exists = True
    except FileNotFoundError:
        exists = False
    except OSError:
        raise SeedFileError("the seed file cannot be opened") from None
    try:
        if exists:
            fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
        elif create:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        else:
            raise SeedFileError("the seed file does not exist")
    except OSError:
        raise SeedFileError("the seed file cannot be opened or created") from None
    try:
        _check_fd(fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _read(fd: int) -> str:
    size = os.fstat(fd).st_size
    return os.pread(fd, size, 0).decode("utf-8", errors="strict") if size else ""


def _split(text: str) -> list[tuple[str | None, str]]:
    """(name, raw block) pairs; a leading block before any header has name None. Raw text is kept exactly."""
    parts, last, name = [], 0, None
    for m in re.finditer(r"^\[([^\]\n]*)\]\n?", text, re.M):
        if m.start() > last or name is not None:
            parts.append((name, text[last:m.start()]))
        name, last = m.group(1), m.start()
    parts.append((name, text[last:]))
    return [(n, raw) for n, raw in parts if raw]


def _write(fd: int, text: str) -> None:
    os.ftruncate(fd, 0)
    data = text.encode()
    off = 0
    while off < len(data):
        off += os.pwrite(fd, data[off:], off)
    os.fsync(fd)


def _clean(v: str) -> str:
    if not isinstance(v, str) or not v or any(c in v for c in "\n\r\t"):
        raise SeedFileError("an entry field is empty or holds a newline, return or tab")
    return v


def _block(name: str, entries) -> str:
    if not _NAME.fullmatch(name or ""):
        raise SeedFileError("the section name is not valid")
    return f"[{name}]\n" + "".join("\t".join(_clean(f) for f in e) + "\n" for e in entries)


def write_section(path: Path, name: str, entries: list[tuple[str, str, str]]) -> None:
    block = _block(name, entries)  # validated before anything is opened or created
    fd = _open(path, create=True)
    try:
        parts, done, out = _split(_read(fd)), False, []
        for n, raw in parts:
            if n == name:
                if not done:
                    out.append(block)
                done = True
            else:
                out.append(raw if raw.endswith("\n") or not raw else raw + "\n")
        if not done:
            out.append(block)
        _write(fd, "".join(out))
    finally:
        os.close(fd)


def remove_section(path: Path, name: str) -> None:
    if not _NAME.fullmatch(name or ""):
        raise SeedFileError("the section name is not valid")
    fd = _open(path, create=False)
    try:
        text = _read(fd)
        kept = "".join(raw for n, raw in _split(text) if n != name)
        if kept != text:
            _write(fd, kept)
    finally:
        os.close(fd)


def read_section_names(path: Path) -> list[str]:
    fd = _open(path, create=False)
    try:
        return [n for n, _ in _split(_read(fd)) if n is not None]
    finally:
        os.close(fd)


def forget(path: Path) -> str:
    """Overwrite with zero bytes, truncate, then unlink. Returns "removed", "truncated" (a bind mount cannot be
    unlinked) or "absent". Never anything from the file."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return "absent"
    fd = _open(path, create=False)
    try:
        size = os.fstat(fd).st_size
        if size:
            os.pwrite(fd, b"\0" * size, 0)
            os.fsync(fd)
        os.ftruncate(fd, 0)
        os.fsync(fd)
        try:
            os.unlink(path)
            return "removed"
        except OSError:
            return "truncated"
    finally:
        os.close(fd)
