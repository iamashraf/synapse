"""Recovery rules as pure decisions over a snapshot, plus the JSON state the caps and holds live in."""
import fcntl
import json
import os
import tempfile
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

ALLOWED: tuple[str, ...] = ("knowledge",)
MIN_BROKEN_S = 60.0
COOLDOWN_S = 600.0
HOUR_S = 3600.0
SERVICE_HOURLY_MAX = 2
GLOBAL_HOURLY_MAX = 3
SWAP_MAX_GB = 6.0


@dataclass(frozen=True)
class Snapshot:
    state: str
    health: str
    broken_for_s: float
    swap_gb: float
    now: float


@dataclass(frozen=True)
class Allow:
    pass


@dataclass(frozen=True)
class Deny:
    status: int
    error: str
    reason: str | None = None


Decision = Allow | Deny


def is_broken(state: str, health: str) -> bool:
    return state in ("exited", "absent", "paused") or health == "unhealthy"


def _escalate(reason: str) -> Deny:
    return Deny(429, "escalate", reason)


class PolicyState:
    """Attempts, holds and first-broken times. An unreadable or malformed file loads as all-held: a gate that cannot count must not recreate.

    While the file is corrupt nothing is written: only clear() repairs it, so a poll can never erase the holds it hides."""

    def __init__(self, path: Path, attempts=None, held=None, broken=None, corrupt=False, reasons=None, pending=None,
                 postures=None):
        self.path = path
        self.pending: dict[str, float] = pending or {}
        self.postures: dict[str, dict] = postures or {}
        # Set by the server: a monotonic clock and the per-process first-seen times, so a forward wall-clock jump cannot skip the 60 s wait.
        self.mono: Callable[[], float] | None = None
        self.mono_seen: dict[str, float] = {}
        self.attempts: dict[str, list[float]] = attempts or {}
        self.held: set[str] = held or set()
        self.broken: dict[str, float] = broken or {}
        self.corrupt = corrupt
        self.reasons: dict[str, str] = reasons or {}

    @classmethod
    def load(cls, path: Path) -> "PolicyState":
        path = Path(path)
        if not path.exists():
            return cls(path)
        try:
            raw = json.loads(path.read_text())
            attempts = {k: [float(t) for t in v] for k, v in raw["attempts"].items()}
            broken = {k: float(v) for k, v in raw["first_broken"].items()}
            held = {str(s) for s in raw["held"]}
            reasons = {str(k): str(v) for k, v in raw.get("held_reasons", {}).items()}
            pending = {str(k): float(v) for k, v in raw.get("pending", {}).items()}
            postures = {str(k): dict(v) for k, v in raw.get("postures", {}).items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return cls(path, corrupt=True)
        # A marker that was never finished means the gate died mid-recovery: the outcome is unknown, so hold.
        held |= set(pending)
        reasons.update({s: "interrupted" for s in pending})
        return cls(path, attempts, held, broken, reasons=reasons, pending=pending, postures=postures)

    @classmethod
    @contextmanager
    def locked(cls, path: Path):
        """Load under a cross-process lock so the CLI and the gate cannot lose each other's writes."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path.with_name(path.name + ".lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield cls.load(path)

    def _save(self) -> None:
        if self.corrupt:
            return
        body = {"attempts": self.attempts, "held": sorted(self.held), "first_broken": self.broken,
                "held_reasons": self.reasons, "pending": self.pending, "postures": self.postures}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name + ".")
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(body))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)
        dfd = os.open(self.path.parent, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)

    def is_held(self, service: str) -> bool:
        return self.corrupt or service in self.held

    def held_reason(self, service: str) -> str | None:
        if self.corrupt:
            return "state_corrupt"
        return (self.reasons.get(service) or "held") if service in self.held else None

    def hold(self, service: str, reason: str = "") -> None:
        self.held.add(service)
        if reason:
            self.reasons[service] = reason
        self._save()

    def clear(self, service: str) -> None:
        # An operator clear is also the repair for a corrupt file: it restarts from empty.
        if self.corrupt:
            self.attempts, self.held, self.broken, self.corrupt, self.reasons = {}, set(), {}, False, {}
            self.pending = {}
        self.held.discard(service)
        self.reasons.pop(service, None)
        self.pending.pop(service, None)
        self._save()

    def record_attempt(self, service: str, now: float) -> None:
        self.attempts.setdefault(service, []).append(now)
        self._save()

    def begin(self, service: str, now: float) -> None:
        """Count the attempt and mark it unfinished, in one write, before the recreate starts."""
        self.attempts.setdefault(service, []).append(now)
        self.pending[service] = now
        self._save()

    def finish(self, service: str) -> None:
        if self.pending.pop(service, None) is not None:
            if self.reasons.get(service) == "interrupted":  # the hold load() derived from this marker
                self.held.discard(service)
                del self.reasons[service]
            self._save()

    def set_posture(self, service: str, posture: dict) -> None:
        if self.postures.get(service) != posture:
            self.postures[service] = posture
            self._save()

    def first_broken(self, service: str, now: float) -> float:
        if service not in self.broken:
            self.broken[service] = now
            self._save()
        return self.broken[service]

    def broken_for(self, service: str, now: float) -> float:
        wall = now - self.first_broken(service, now)
        if self.mono is None:
            return wall
        return min(wall, self.mono() - self.mono_seen.setdefault(service, self.mono()))

    def mark_healthy(self, service: str) -> None:
        self.mono_seen.pop(service, None)
        if self.broken.pop(service, None) is not None:
            self._save()

    def in_window(self, service: str | None, now: float, span: float) -> int:
        # now - t < span also holds when the clock jumped back (t in the future), so a jump never frees a cap.
        names = [service] if service else list(self.attempts)
        return sum(1 for n in names for t in self.attempts.get(n, []) if now - t < span)


def decide(service: str, snap: Snapshot, st: PolicyState, stop_file_exists: bool) -> Decision:
    if service not in ALLOWED:
        return Deny(403, "service_not_allowed")
    if stop_file_exists:
        return _escalate("stop_file")
    if st.is_held(service):
        return _escalate("held")
    if not is_broken(snap.state, snap.health) or snap.broken_for_s < MIN_BROKEN_S:
        return Deny(409, "not_unhealthy")
    if snap.swap_gb > SWAP_MAX_GB:
        return _escalate("swap_high")
    if st.in_window(service, snap.now, COOLDOWN_S):
        return _escalate("cooldown")
    if st.in_window(service, snap.now, HOUR_S) >= SERVICE_HOURLY_MAX:
        return _escalate("hourly_cap")
    if st.in_window(None, snap.now, HOUR_S) >= GLOBAL_HOURLY_MAX:
        return _escalate("global_cap")
    return Allow()
