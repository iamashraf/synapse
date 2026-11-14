"""ONE advisory lock file, `<flows root>/.lock`: writers (store._commit, lines._write and the whole read-modify-write
of each store/lines function) hold it exclusively, call-state holds it shared while it reads the set. Re-entrant per
thread: an inner `flow_lock` of the same root only counts. Limit (shortcut): taking an exclusive lock while the same
thread holds only a shared one is refused, not upgraded."""
import contextlib
import fcntl
import functools
import inspect
import os
import threading
import time
from pathlib import Path

LOCK = ".lock"
TIMEOUT = 30.0  # seconds a caller waits for the lock before LockTimeout


class LockTimeout(Exception):
    pass


def _flock(fd: int, shared: bool, timeout: float) -> None:
    """flock by polling, so a lock held too long raises instead of blocking forever."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(fd, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise LockTimeout(f"flows lock not free after {timeout:g}s") from None
            time.sleep(0.01)
_held = threading.local()  # root -> [fd, shared, depth]


@contextlib.contextmanager
def flow_lock(root: Path, shared: bool = False, timeout: float = TIMEOUT):
    held = _held.__dict__.setdefault("roots", {})
    key = str(root)
    if key in held:
        entry = held[key]
        if entry[1] and not shared:
            raise RuntimeError("flow lock: cannot go from shared to exclusive")
        entry[2] += 1
        try:
            yield
        finally:
            entry[2] -= 1
        return
    fd = None
    try:
        if shared:  # a read-only mount or a missing root: read without the lock rather than fail
            with contextlib.suppress(OSError):
                fd = os.open(Path(root) / LOCK, os.O_RDONLY)
        else:
            Path(root).mkdir(parents=True, exist_ok=True)
            fd = os.open(Path(root) / LOCK, os.O_RDWR | os.O_CREAT, 0o600)
        if fd is not None:
            _flock(fd, shared, timeout)
        held[key] = [fd, shared, 1]
        try:
            yield
        finally:
            del held[key]
    finally:
        if fd is not None:
            os.close(fd)  # closing releases the flock


def locked(fn):
    """Run a writer under the exclusive lock of its `root` argument (default included)."""
    sig = inspect.signature(fn)

    @functools.wraps(fn)
    def wrapper(*a, **kw):
        bound = sig.bind(*a, **kw)
        bound.apply_defaults()
        root = Path(bound.arguments["root"])
        if not root.is_dir():  # shortcut: a first write into a missing root is not locked (a refusal must not create it); _commit still locks
            return fn(*a, **kw)
        with flow_lock(root):
            return fn(*a, **kw)

    return wrapper
