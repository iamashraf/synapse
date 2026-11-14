"""Enrolled voiceprint templates: embeddings only, never audio. No method returns a template or a score's inputs.

On disk the store is one sealed file (AES-256-GCM, see seal.py) holding JSON of customer ID -> 256 floats. The key is
read from a file (never an environment value). Both files must be mode 600. Enrolment (Task 5) uses
`VoicePrints(templates).save(path, key)` and `read_key_file(path)`."""
import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path

import numpy as np

from synapse.voiceprint import EMBEDDING_DIM
from .seal import open_sealed, seal

DEFAULT_THRESHOLD = 0.5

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


class VoicePrints:
    def __init__(self, templates: Mapping[str, np.ndarray] | None = None, path: Path | None = None,
                 key: bytes | None = None):
        self._t = {cid: _unit(v) for cid, v in (templates or {}).items()}
        self.path, self._key = path, key

    def __repr__(self) -> str:
        return f"VoicePrints({len(self._t)} customers)"

    @classmethod
    def load(cls, path: Path, key_file: str | Path | None) -> "VoicePrints":
        """ValueError for a missing key file, a mode with group or other bits, a failed seal or bad contents."""
        path = Path(path)
        if not key_file:
            raise ValueError("no key file configured")
        key = read_key_file(key_file)
        _owner_only(path)
        try:
            data = json.loads(open_sealed(path.read_bytes(), key))
        except json.JSONDecodeError:
            raise ValueError("sealed contents are not JSON") from None
        if not isinstance(data, dict):
            raise ValueError("sealed contents are not an object")
        return cls(data, path, key)

    def has(self, customer_id: str) -> bool:
        return customer_id in self._t

    def score(self, customer_id: str, probe: np.ndarray) -> float | None:
        t = self._t.get(customer_id)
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

    def enrol(self, customer_id: str, vecs) -> None:
        """Store the mean of the unit-normalised samples. Sealed to disk first: a failed write stores nothing (ValueError
        with no store path or key, since an enrolment that could not survive a restart is refused, not half-made)."""
        if self.path is None or self._key is None:
            raise ValueError("no sealed store to enrol into")
        if not len(vecs):
            raise ValueError("no samples")
        mean = _unit(np.mean([_unit(v) for v in vecs], axis=0))
        VoicePrints({**self._t, customer_id: mean}).save(self.path, self._key)
        self._t[customer_id] = mean

    def delete(self, customer_id: str) -> bool:
        if customer_id not in self._t:
            return False
        if self.path is not None:  # rewrite first: a failed write leaves the template in place and the caller sees the error
            rest = VoicePrints({c: v for c, v in self._t.items() if c != customer_id})
            rest.save(self.path, self._key)
        del self._t[customer_id]
        return True
