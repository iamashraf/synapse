import math
import os
import re
import threading
from typing import NamedTuple, Protocol


class Refusal(NamedTuple):
    reason: str  # "rate_limit", "client_cap" or "concurrent_cap"
    retry_after: float  # seconds until an attempt could be admitted


class CallLimiter(Protocol):
    """`now` is a per-process monotonic reading, so a store shared between processes must supply a common clock."""

    def admit(self, client: str, now: float, call_id: str) -> Refusal | None: ...  # records the call if admitted
    def release(self, call_id: str) -> None: ...  # call ended or creation failed; unknown ids are ignored
    def mark_joined(self, call_id: str) -> None: ...  # the caller is in the room; unknown ids are ignored
    def clear(self) -> None: ...  # forget every call and every client's history (test posture reset only)
    def restore(self, call_id: str, client: str, admitted: float, joined: bool) -> None: ...  # a call reloaded after a restart
    def take_lapsed(self, now: float) -> list[str]: ...  # ids of calls that expired (unjoined past the token life, or joined past max seconds) since the last call; each is returned once


OVERFLOW = "\0overflow"  # shared key for every client that arrives while the table is full; no real address contains NUL


class InMemoryCallLimiter:
    """Per-client sliding-window rate limit and live-call cap, plus a global live-call cap. Single process only.

    A call nobody joined expires `token_ttl` seconds after admission (its room token is dead by then); a joined call
    expires after `max_seconds`.

    When the client table is full, new clients share one overflow bucket with the same per-client limits, so memory
    stays bounded and known clients are unaffected.

    shortcut: state lives in this process, so replicas would each allow the full limit, and `now` is this process's
    monotonic clock, so a shared store also needs a common clock; swap one in behind CallLimiter before running more
    than one call-state instance.
    """

    def __init__(self, rate_limit: int, window: float, max_concurrent: int, max_seconds: float, max_clients: int,
                 max_per_client: int, token_ttl: float | None = None):
        self.rate_limit, self.window, self.max_concurrent = rate_limit, window, max_concurrent
        self.max_seconds, self.max_clients, self.max_per_client = max_seconds, max_clients, max_per_client
        self.token_ttl = max_seconds if token_ttl is None else min(token_ttl, max_seconds)  # unjoined calls never outlive joined ones
        self._lock = threading.Lock()
        self._clients: dict[str, list[float]] = {}  # admit times; dict order is least recently admitted first
        self._live: dict[str, tuple[float, str]] = {}  # call_id -> (admit time, client key); oldest first
        self._per_client: dict[str, int] = {}  # client key -> live calls
        self._joined: set[str] = set()  # live calls whose caller is in the room
        self._lapsed: list[str] = []  # calls that expired (unjoined past the token life, or joined past max seconds), until take_lapsed hands them over

    def admit(self, client: str, now: float, call_id: str) -> Refusal | None:
        with self._lock:
            self._expire(now)
            known = len(self._clients) - (OVERFLOW in self._clients)
            key = client if client in self._clients or known < self.max_clients else OVERFLOW
            times = [t for t in self._clients.get(key, []) if t > now - self.window]
            if len(times) >= self.rate_limit:
                return Refusal("rate_limit", times[0] + self.window - now)
            if self._per_client.get(key, 0) >= self.max_per_client:
                oldest = next(t for t, k in self._live.values() if k == key)
                return Refusal("client_cap", oldest + self.max_seconds - now)
            if len(self._live) >= self.max_concurrent:
                return Refusal("concurrent_cap", next(iter(self._live.values()))[0] + self.max_seconds - now)
            times.append(now)
            self._clients.pop(key, None)  # re-insert so the dict stays ordered by last admit
            self._clients[key] = times
            self._live[call_id] = (now, key)
            self._per_client[key] = self._per_client.get(key, 0) + 1
            return None

    def release(self, call_id: str) -> None:
        with self._lock:
            self._drop(call_id)

    def restore(self, call_id: str, client: str, admitted: float, joined: bool) -> None:
        """Re-register a call reloaded after a restart, so the live caps and its remaining life carry over.

        The rate-window history is not restored: it is short-lived and not stored, so a restart forgives recent admits.
        Call in created order, since the oldest live call sets the retry hint."""
        with self._lock:
            known = len(self._clients) - (OVERFLOW in self._clients)
            key = client if client in self._clients or known < self.max_clients else OVERFLOW
            self._live[call_id] = (admitted, key)
            self._per_client[key] = self._per_client.get(key, 0) + 1
            if joined:
                self._joined.add(call_id)

    def mark_joined(self, call_id: str) -> None:
        with self._lock:
            if call_id in self._live:
                self._joined.add(call_id)

    def take_lapsed(self, now: float) -> list[str]:
        with self._lock:
            self._expire(now)
            lapsed, self._lapsed = self._lapsed, []
            return lapsed

    def clear(self) -> None:
        with self._lock:
            self._clients.clear(), self._live.clear(), self._per_client.clear(), self._joined.clear(), self._lapsed.clear()

    def _drop(self, call_id: str) -> None:
        self._joined.discard(call_id)
        entry = self._live.pop(call_id, None)
        if entry and self._per_client[entry[1]] == 1:
            del self._per_client[entry[1]]
        elif entry:
            self._per_client[entry[1]] -= 1

    def _expire(self, now: float) -> None:
        for call_id, (admitted, _) in list(self._live.items()):  # not just the oldest: a younger unjoined call can be due first
            joined = call_id in self._joined
            if admitted <= now - (self.max_seconds if joined else self.token_ttl):
                self._drop(call_id)
                self._lapsed.append(call_id)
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


def env_list(name: str, default: list[str], valid: re.Pattern) -> list[str]:
    """Read a comma-separated list of exact values; an empty list or an entry that is not valid stops startup."""
    raw = os.environ.get(name)
    items = default if raw is None else raw.split(",")
    if not items or not all(valid.fullmatch(i) for i in items):
        raise ValueError(f"{name} must be a comma-separated list of exact values, none empty or wildcard")  # raw not echoed
    return items


ORIGIN = re.compile(r"https?://[A-Za-z0-9.\-]+(:\d{1,5})?|https?://\[[0-9A-Fa-f:]+\](:\d{1,5})?")
HOST = re.compile(r"[A-Za-z0-9.\-]+(:\d{1,5})?|\[[0-9A-Fa-f:]+\](:\d{1,5})?")
