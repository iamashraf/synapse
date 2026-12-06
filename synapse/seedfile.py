"""The demo credentials file: `[section]` blocks of `kind<TAB>name<TAB>secret` lines, shared by the console and call-state seeds.

It is the only copy of the demo secrets, so every path here is strict: an existing file is opened only when it is a
regular, non-symlink file owned by this user with mode exactly 0600; a missing one is created 0600 with O_EXCL. A write
holds an exclusive lock (5 s timeout) and rewrites the file atomically (temp file, fsync, rename; a single-file bind
mount that cannot be renamed over falls back to a rolled-back in-place write). Other sections stay byte-identical. Nothing here prints or logs, and errors name neither content nor path.
"""
import errno
import fcntl
import os
import re
import secrets
import stat
import time
from pathlib import Path

_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_HEADER = re.compile(r"\[([^\]\n]*)\]\n?")


class SeedFileError(Exception):
    pass


LOCK_TIMEOUT = 5.0  # seconds a writer waits for the lock before giving up
_INPLACE_ERRNOS = (errno.EBUSY, errno.EXDEV, errno.EPERM)  # replace refused: a single-file bind mount


class _Replaced(Exception):
    """The opened file has no links left: another writer renamed its new file over the path since our open."""


def _check_fd(fd: int) -> None:
    st = os.fstat(fd)
    if st.st_nlink == 0:  # not a hard link: our inode was replaced, so _open starts over on the path
        raise _Replaced
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o600:
        raise SeedFileError("the seed file must be a regular file you own with mode 0600")
    if st.st_nlink != 1:
        raise SeedFileError("the seed file must not be hard-linked")


def _check_parent(path: Path) -> None:
    try:
        m = os.stat(path.parent).st_mode
    except OSError:
        raise SeedFileError("the seed file's directory cannot be read") from None
    if m & 0o022 and not m & stat.S_ISVTX:
        raise SeedFileError("the seed file's directory must not be writable by group or others")


def _lock(fd: int) -> None:
    end = time.monotonic() + LOCK_TIMEOUT
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= end:
                raise SeedFileError("the seed file is locked by another process") from None
            time.sleep(0.05)


def _open(path: Path, create: bool) -> int:
    """A locked fd on the file, validated; created 0600 when absent (and `create`). The lock is only good if the path
    still names the inode we locked (a writer that replaced the file meanwhile makes us start over)."""
    path = Path(path)
    _check_parent(path)
    for _ in range(20):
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
        except FileExistsError:
            continue  # created by someone else since the lstat
        except FileNotFoundError:
            if exists:
                continue
            raise SeedFileError("the seed file cannot be opened or created") from None
        except OSError:
            raise SeedFileError("the seed file cannot be opened or created") from None
        try:
            _check_fd(fd)
            _lock(fd)
            try:
                same = os.fstat(fd).st_ino == os.lstat(path).st_ino
            except OSError:
                same = False
            if same:
                return fd
        except _Replaced:  # falls through to the close below and a new open of the path
            pass
        except BaseException:
            os.close(fd)
            raise
        os.close(fd)
    raise SeedFileError("the seed file keeps changing")


def _read(fd: int) -> str:
    size = os.fstat(fd).st_size
    try:
        return os.pread(fd, size, 0).decode("utf-8", errors="strict") if size else ""
    except UnicodeDecodeError:
        raise SeedFileError("the seed file is not valid text") from None


def _split(text: str) -> list[tuple[str | None, str]]:
    """(name, raw block) pairs; a leading block before any header has name None. Raw text is kept exactly."""
    parts, last, name = [], 0, None
    for m in re.finditer(r"^\[([^\]\n]*)\]\n?", text, re.M):
        if m.start() > last or name is not None:
            parts.append((name, text[last:m.start()]))
        name, last = m.group(1), m.start()
    parts.append((name, text[last:]))
    return [(n, raw) for n, raw in parts if raw]


def _write_all(fd: int, data: bytes) -> None:
    off = 0
    while off < len(data):
        off += os.write(fd, data[off:])
    os.fsync(fd)


def _in_place(fd: int, data: bytes, old: bytes) -> None:
    """Truncate and write; on ANY failure put the old bytes back (best effort) and raise."""
    try:
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        _write_all(fd, data)
    except BaseException as e:
        try:
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            _write_all(fd, old)
        except OSError:
            pass
        if isinstance(e, Exception):
            raise SeedFileError("the seed file could not be written") from None
        raise  # Ctrl-C or a cancel stays what it is: rolled back, never reported as a write failure


def _write(fd: int, path: Path, text: str) -> None:
    """Replace the file's content: a 0600 temp file in the same directory, fsynced, renamed over the target, then the
    directory fsynced. A crash or full disk leaves the old file whole. When rename is refused (a single-file bind
    mount) the content is rewritten in place with a rollback."""
    path, data = Path(path), text.encode()
    old = os.pread(fd, os.fstat(fd).st_size, 0)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    try:
        tfd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    except OSError:
        raise SeedFileError("the seed file could not be written") from None
    try:
        try:
            _write_all(tfd, data)
        finally:
            os.close(tfd)
        try:
            os.replace(tmp, path)
        except OSError as e:
            if e.errno not in _INPLACE_ERRNOS:
                raise
            os.unlink(tmp)
            return _in_place(fd, data, old)
    except SeedFileError:
        raise
    except BaseException as e:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        if isinstance(e, Exception):
            raise SeedFileError("the seed file could not be written") from None
        raise  # Ctrl-C or a cancel stays what it is
    try:
        dfd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass  # the rename is done; a directory fsync that fails changes nothing we can undo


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
        _write(fd, path, "".join(out))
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
            _write(fd, path, kept)
    finally:
        os.close(fd)


def read_section_names(path: Path) -> list[str]:
    fd = _open(path, create=False)
    try:
        return [n for n, _ in _split(_read(fd)) if n is not None]
    finally:
        os.close(fd)


def read_section(path: Path, name: str) -> list[tuple[str, ...]]:
    """The section's entries as (kind, name, secret) tuples; [] when the section is absent."""
    fd = _open(path, create=False)
    try:
        raw = next((r for n, r in _split(_read(fd)) if n == name), "")
    finally:
        os.close(fd)
    return [tuple(line.split("\t")) for line in raw.splitlines()[1:] if line]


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


def write_text_0600(path: Path, text: str) -> None:
    """Replace a whole file (e.g. the demo roster) with the same checks and atomic rewrite as the sections."""
    path = Path(path)
    fd = _open(path, create=True)
    try:
        _write(fd, path, text)
    finally:
        os.close(fd)


def read_text(path: Path) -> str:
    fd = _open(path, create=False)
    try:
        return _read(fd)
    finally:
        os.close(fd)
