"""Recovery rules as pure decisions over a snapshot, plus the JSON state the caps and holds live in."""
import json
import os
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
    """Attempts, holds and first-broken times. An unreadable or malformed file loads as all-held: a gate that cannot count must not recreate."""

    def __init__(self, path: Path, attempts=None, held=None, broken=None, corrupt=False, reasons=None):
        self.path = path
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
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return cls(path, corrupt=True)
        return cls(path, attempts, held, broken, reasons=reasons)

    def _save(self) -> None:
        body = {"attempts": self.attempts, "held": sorted(self.held), "first_broken": self.broken,
                "held_reasons": self.reasons}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(body))
        os.replace(tmp, self.path)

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
        self.held.discard(service)
        self.reasons.pop(service, None)
        self._save()

    def record_attempt(self, service: str, now: float) -> None:
        self.attempts.setdefault(service, []).append(now)
        self._save()

    def first_broken(self, service: str, now: float) -> float:
        if service not in self.broken:
            self.broken[service] = now
            self._save()
        return self.broken[service]

    def mark_healthy(self, service: str) -> None:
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
