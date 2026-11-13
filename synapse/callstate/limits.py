import math
import os
import threading
from typing import NamedTuple, Protocol


class Refusal(NamedTuple):
    reason: str  # "rate_limit" or "concurrent_cap"
    retry_after: float  # seconds until an attempt could be admitted


class CallLimiter(Protocol):
    def admit(self, client: str, now: float, call_id: str) -> Refusal | None: ...  # records the call if admitted
    def release(self, call_id: str) -> None: ...  # call ended or creation failed; unknown ids are ignored


class InMemoryCallLimiter:
    """Per-client sliding-window rate limit plus a cap on live calls. Single process only.

    shortcut: state lives in this process, so replicas would each allow the full limit; swap in a shared store
    behind CallLimiter before running more than one call-state instance.
    """

    def __init__(self, rate_limit: int, window: float, max_concurrent: int, max_seconds: float, max_clients: int):
        self.rate_limit, self.window, self.max_concurrent = rate_limit, window, max_concurrent
        self.max_seconds, self.max_clients = max_seconds, max_clients
        self._lock = threading.Lock()
        self._clients: dict[str, list[float]] = {}  # admit times; dict order is least recently admitted first
        self._live: dict[str, float] = {}  # call_id -> admit time; dict order is oldest first

    def admit(self, client: str, now: float, call_id: str) -> Refusal | None:
        with self._lock:
            self._expire(now)
            times = [t for t in self._clients.get(client, []) if t > now - self.window]
            if not times and len(self._clients) >= self.max_clients and client not in self._clients:
                oldest = next(iter(self._clients.values()))[-1]  # fail closed: no room for a new client
                return Refusal("rate_limit", oldest + self.window - now)
            if len(times) >= self.rate_limit:
                return Refusal("rate_limit", times[0] + self.window - now)
            if len(self._live) >= self.max_concurrent:
                return Refusal("concurrent_cap", next(iter(self._live.values())) + self.max_seconds - now)
            times.append(now)
            self._clients.pop(client, None)  # re-insert so the dict stays ordered by last admit
            self._clients[client] = times
            self._live[call_id] = now
            return None

    def release(self, call_id: str) -> None:
        with self._lock:
            self._live.pop(call_id, None)

    def _expire(self, now: float) -> None:
        while self._live and next(iter(self._live.values())) <= now - self.max_seconds:
            del self._live[next(iter(self._live))]
        while self._clients and next(iter(self._clients.values()))[-1] <= now - self.window:
            del self._clients[next(iter(self._clients))]


def env_setting(name: str, default: str, kind: type, low: float, high: float = math.inf) -> int | float:
    """Read one numeric setting; a value that does not parse or breaks its range stops startup."""
    raw = os.environ.get(name, default)
    try:
        value = kind(raw)
        ok = math.isfinite(value) and value >= low and value <= high and (low > 0 or value > 0)
    except ValueError:
        ok = False
    if not ok:
        raise ValueError(f"{name} must be a {kind.__name__} from {low} to {high}")  # the raw value is not echoed
    return value
