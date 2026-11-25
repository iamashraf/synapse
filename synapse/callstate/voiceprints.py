"""Enrolled voiceprint templates: embeddings only, never audio. No method returns a template or a score's inputs.

On disk the store is one sealed file (AES-256-GCM, see seal.py) holding JSON of customer ID -> 256 floats. The key is
read from a file (never an environment value). Both files must be mode 600. Enrolment (Task 5) uses
`VoicePrints(templates).save(path, key)` and `read_key_file(path)`."""
import contextlib
import fcntl
import json
import logging
import os
import tempfile
import threading
import time
from collections.abc import Mapping
from pathlib import Path

import numpy as np

from synapse.voiceprint import EMBEDDING_DIM
from .seal import open_sealed, seal

DEFAULT_THRESHOLD = 0.5
STALE_TEMP_SECONDS = 600  # a `.vp-*` temp older than this was left by a killed writer (a write takes well under a second)
log = logging.getLogger("synapse.callstate")

# fixed audit and refusal texts for the voice routes; one place, easy to move into a shared reasons module
REASON_NO_MATCH = "no match"  # a wrong probe, an unenrolled or unknown customer and a locked customer all read the same
REASON_TOO_MANY_ATTEMPTS = "too many attempts"  # the per-call cap; says nothing about any customer
REASON_TIER_TOO_LOW = "tier too low"
REASON_DOB_LOCKED = "date of birth locked"
REASON_DOB_UNAVAILABLE = "date of birth unavailable"  # the service has no pepper, so no hash can exist
REASON_CALL_ENDED = "call ended"
REASON_OTP_WRONG, REASON_OTP_EXPIRED, REASON_OTP_DEAD = "wrong code", "code expired", "no live code"


def _owner_only(path: Path) -> None:
    if os.stat(path).st_mode & 0o077:
        raise ValueError(f"{path.name} must be readable by its owner only (group or others have access)")


def read_key_file(path: str | Path) -> bytes:
    """32 raw bytes, or 64 hex characters, from a mode 600 file."""
    p = Path(path)
    _owner_only(p)
    raw = p.read_bytes()
    if len(raw) != 32:
        try:
            raw = bytes.fromhex(raw.decode().strip())
        except ValueError:
            raise ValueError("key file must hold 32 raw bytes or 64 hex characters") from None
    if len(raw) != 32:
        raise ValueError("key file must hold 32 raw bytes or 64 hex characters")
    return raw


def _unit(vec) -> np.ndarray:
    v = np.asarray(vec, dtype=np.float64)
    if v.shape != (EMBEDDING_DIM,) or not np.isfinite(v).all():
        raise ValueError(f"a template must be {EMBEDDING_DIM} finite floats")
    n = np.linalg.norm(v)
    if n == 0:
        raise ValueError("a template must not be all zero")
    return v / n


def _read(path: Path, key: bytes) -> dict:
    """The sealed file's templates; ValueError for a loose mode, a failed seal or bad contents."""
    _owner_only(path)
    try:
        data = json.loads(open_sealed(path.read_bytes(), key))
    except json.JSONDecodeError:
        raise ValueError("sealed contents are not JSON") from None
    if not isinstance(data, dict):
        raise ValueError("sealed contents are not an object")
    return {cid: _unit(v) for cid, v in data.items()}


def _sig(path: Path):
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return None
    return st.st_ino, st.st_mtime_ns, st.st_size


def _sweep(folder: Path) -> None:
    """Remove `.vp-*` temps a killed writer left (each holds a sealed copy). Best effort: a read-only folder is skipped."""
    cutoff = time.time() - STALE_TEMP_SECONDS
    try:
        for p in folder.glob(".vp-*"):
            if p.stat().st_mtime < cutoff:
                p.unlink(missing_ok=True)
    except OSError:
        pass


class VoicePrints:
    """Every change re-reads the sealed file under flock on `<folder>/.vp.lock` (each change opens its own descriptor, so the
    flock serialises this process's threads as well as other processes), applies itself to what the file holds, and replaces
    the file atomically. Reads reload when the file changed, so a template another writer added or removed is seen without a
    restart. A file that does not open fails closed: nobody matches, and a change raises instead of answering from memory."""

    _LOCK_WAIT = 5.0  # seconds to wait for another writer; then TimeoutError, so a hung writer never stalls call-state

    def __init__(self, templates: Mapping[str, np.ndarray] | None = None, path: Path | None = None,
                 key: bytes | None = None, key_file: str | Path | None = None):
        self._t = {cid: _unit(v) for cid, v in (templates or {}).items()}
        self.path, self._key, self._key_file = (Path(path) if path is not None else None), key, key_file
        self._mu = threading.Lock()  # guards the read-side reload only
        self._seen = None  # the file state self._t reflects; None until a load or a write (a file found then is read, not trusted)
        self._bad = None  # the file state that failed to open (reads stay empty without retrying it)

    def __repr__(self) -> str:
        return f"VoicePrints({len(self._t)} customers)"

    @classmethod
    def load(cls, path: Path, key_file: str | Path | None) -> "VoicePrints":
        """ValueError for a missing key file, a mode with group or other bits, a failed seal or bad contents."""
        path = Path(path)
        if not key_file:
            raise ValueError("no key file configured")
        key = read_key_file(key_file)
        seen = _sig(path)
        vp = cls(_read(path, key), path, key)
        vp._seen = seen
        _sweep(path.parent)
        return vp

    def _k(self) -> bytes:
        if self._key is None:
            if not self._key_file:
                raise ValueError("no key file configured")
            self._key = read_key_file(self._key_file)
        return self._key

    @contextlib.contextmanager
    def _locked(self):
        if self.path is None:
            with self._mu:
                yield
            return
        fd = os.open(self.path.parent / ".vp.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            deadline = time.monotonic() + self._LOCK_WAIT
            while True:  # shortcut: flock across containers on a shared virtiofs mount is unverified; the re-read and atomic replace hold in-process
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("voiceprint store busy") from None
                    time.sleep(0.05)
            _sweep(self.path.parent)
            yield
        finally:
            os.close(fd)

    def _current(self) -> dict:
        """Under the lock: what the file holds now. No file: empty once a file was seen (moved aside), else memory."""
        if self.path is None:
            return dict(self._t)
        sig = _sig(self.path)
        if sig is None:
            return {} if self._seen is not None else dict(self._t)
        if sig == self._seen:
            return dict(self._t)
        return _read(self.path, self._k())

    def _commit(self, templates: dict) -> None:
        if self.path is not None:
            VoicePrints(templates).save(self.path, self._k())
            self._seen, self._bad = _sig(self.path), None
        self._t = templates

    def _templates(self) -> dict:
        """For reads: reload when another writer replaced the file. A file that does not open or is gone: nobody matches."""
        if self.path is None:
            return self._t
        sig = _sig(self.path)
        if sig != self._seen and (sig is None or sig != self._bad):
            with self._mu:
                if sig is None:
                    self._t, self._seen = {}, None
                else:
                    try:
                        self._t, self._seen = _read(self.path, self._k()), sig
                    except Exception as e:  # the type only; _seen stays put, so a change re-reads the file and fails closed
                        log.error("voiceprint store reload refused: %s", type(e).__name__)
                        self._t, self._bad = {}, sig
        return {} if sig is not None and sig == self._bad else self._t

    def has(self, customer_id: str) -> bool:
        return customer_id in self._templates()

    def score(self, customer_id: str, probe: np.ndarray) -> float | None:
        t = self._templates().get(customer_id)
        if t is None:
            return None
        p = np.asarray(probe, dtype=np.float64)
        n = np.linalg.norm(p)
        return float(t @ p / n) if n else 0.0

    def save(self, path: Path, key: bytes) -> None:
        """Seal to `path` (mode 600, atomic, fresh nonce)."""
        path = Path(path)
        blob = seal(json.dumps({c: v.tolist() for c, v in self._t.items()}).encode(), key)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".vp-")  # mkstemp creates the file mode 600
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(blob)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        dfd = os.open(path.parent, os.O_RDONLY)  # the rename is durable once the folder's entry is on disk
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)

    def enrol(self, customer_id: str, vecs) -> None:
        """Store the mean of the unit-normalised samples. Sealed to disk first: a failed write stores nothing (ValueError
        with no store path or key, since an enrolment that could not survive a restart is refused, not half-made)."""
        if self.path is None or (self._key is None and not self._key_file):
            raise ValueError("no sealed store to enrol into")
        if not len(vecs):
            raise ValueError("no samples")
        mean = _unit(np.mean([_unit(v) for v in vecs], axis=0))
        with self._locked():
            self._commit({**self._current(), customer_id: mean})

    def delete(self, customer_id: str) -> bool:
        """True when the file or memory held the id. Rewrite first: a failed write leaves the template and the caller sees
        the error. A second forget of the same id is a no-op that answers False."""
        with self._locked():
            cur = self._current()
            had = customer_id in cur or customer_id in self._t
            if customer_id in cur:
                self._commit({c: v for c, v in cur.items() if c != customer_id})
            else:
                self._t.pop(customer_id, None)
            return had
