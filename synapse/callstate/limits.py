import math
import os
import re
import threading
from collections import deque
from typing import NamedTuple, Protocol


class Refusal(NamedTuple):
    reason: str  # "rate_limit", "client_cap", "peer_cap" or "concurrent_cap"; "escalation_cap" or "escalation_ceiling" from admit_escalation
    retry_after: float  # seconds until an attempt could be admitted


class CallLimiter(Protocol):
    """`now` is a per-process monotonic reading, so a store shared between processes must supply a common clock."""

    def admit(self, client: str, now: float, call_id: str, peer: str | None = None) -> Refusal | None: ...  # records the call if admitted
    def admit_escalation(self, call_id: str, now: float) -> Refusal | None: ...  # counts a new escalation for the call's peer and the ceiling if admitted
    def release(self, call_id: str) -> None: ...  # call ended or creation failed; unknown ids are ignored
    def mark_joined(self, call_id: str) -> None: ...  # the caller is in the room; unknown ids are ignored
    def clear(self) -> None: ...  # forget every call and every client's history (test posture reset only)
    def restore(self, call_id: str, client: str, admitted: float, joined: bool) -> None: ...  # a call reloaded after a restart
    def take_lapsed(self, now: float) -> list[str]: ...  # ids of calls that expired (unjoined past the token life, or joined past max seconds) since the last call; each is returned once


OVERFLOW = "\0overflow"  # shared key for every client that arrives while the table is full; no real address contains NUL
ESCALATION_WINDOW = 3600.0  # the escalation cap counts per hour


class InMemoryCallLimiter:
    """Per-client sliding-window rate limit and live-call cap, plus a global live-call cap. Single process only.

    A call admitted with a peer key (the customer gateway's real client, keyed and hashed by call-state, ADR 0097) also counts
    against that peer's live-call cap, and the peer's new escalations are capped per sliding hour. A call with no peer key
    counts its escalations on its own: its client may be the gateway, which everyone shares. Every new escalation also
    counts against one global ceiling per sliding hour, across all peers and calls, so callers with no peer key (or many
    peers) cannot flood the team either.

    A call nobody joined expires `token_ttl` seconds after admission (its room token is dead by then); a joined call
    expires after `max_seconds`.

    When the client table is full, new clients share one overflow bucket with the same per-client limits, so memory
    stays bounded and known clients are unaffected.

    shortcut: state lives in this process, so replicas would each allow the full limit, and `now` is this process's
    monotonic clock, so a shared store also needs a common clock; a restart forgets every peer key and escalation count,
    the global ceiling's included (restored calls come back with no peer); swap one in behind CallLimiter before running more than one call-state
    instance.
    """

    def __init__(self, rate_limit: int, window: float, max_concurrent: int, max_seconds: float, max_clients: int,
                 max_per_client: int, token_ttl: float | None = None, max_per_peer: int = 3, escalations_per_hour: int = 10,
                 escalations_global_hour: int = 120):
        self.rate_limit, self.window, self.max_concurrent = rate_limit, window, max_concurrent
        self.max_seconds, self.max_clients, self.max_per_client = max_seconds, max_clients, max_per_client
        self.token_ttl = max_seconds if token_ttl is None else min(token_ttl, max_seconds)  # unjoined calls never outlive joined ones
        self._lock = threading.Lock()
        self._clients: dict[str, list[float]] = {}  # admit times; dict order is least recently admitted first
        self._live: dict[str, tuple[float, str]] = {}  # call_id -> (admit time, client key); oldest first
        self._per_client: dict[str, int] = {}  # client key -> live calls
        self._joined: set[str] = set()  # live calls whose caller is in the room
        self._lapsed: list[str] = []  # calls that expired (unjoined past the token life, or joined past max seconds), until take_lapsed hands them over
        self.max_per_peer, self.escalations_per_hour, self.escalations_global_hour = max_per_peer, escalations_per_hour, escalations_global_hour
        self._peer_of: dict[str, str] = {}  # live call_id -> peer key; memory only, never stored or logged
        self._per_peer: dict[str, int] = {}  # peer key -> live calls; bounded by the live calls themselves
        self._escalations: dict[str, list[float]] = {}  # peer key (or call id) -> new-escalation times; least recently counted first
        self._global: deque[float] = deque()  # every admitted new escalation's time in the last hour; at most the ceiling long

    def admit(self, client: str, now: float, call_id: str, peer: str | None = None) -> Refusal | None:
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
            if peer is not None and self._per_peer.get(peer, 0) >= self.max_per_peer:
                oldest = next(self._live[c][0] for c, p in self._peer_of.items() if p == peer)
                return Refusal("peer_cap", oldest + self.max_seconds - now)
            if len(self._live) >= self.max_concurrent:
                return Refusal("concurrent_cap", next(iter(self._live.values()))[0] + self.max_seconds - now)
            times.append(now)
            self._clients.pop(key, None)  # re-insert so the dict stays ordered by last admit
            self._clients[key] = times
            self._live[call_id] = (now, key)
            self._per_client[key] = self._per_client.get(key, 0) + 1
            if peer is not None:
                self._peer_of[call_id] = peer
                self._per_peer[peer] = self._per_peer.get(peer, 0) + 1
            return None

    def admit_escalation(self, call_id: str, now: float) -> Refusal | None:
        """Count one new escalation for the call's peer and the ceiling, or refuse when the peer had `escalations_per_hour`
        in the last hour (asked first), or everyone together had `escalations_global_hour`. Only an admit counts, on both."""
        with self._lock:
            while self._escalations and next(iter(self._escalations.values()))[-1] <= now - ESCALATION_WINDOW:
                del self._escalations[next(iter(self._escalations))]
            peer = self._peer_of.get(call_id, call_id)
            known = len(self._escalations) - (OVERFLOW in self._escalations)
            key = peer if peer in self._escalations or known < self.max_clients else OVERFLOW
            times = [t for t in self._escalations.get(key, []) if t > now - ESCALATION_WINDOW]
            if len(times) >= self.escalations_per_hour:
                return Refusal("escalation_cap", times[0] + ESCALATION_WINDOW - now)
            while self._global and self._global[0] <= now - ESCALATION_WINDOW:
                self._global.popleft()
            if len(self._global) >= self.escalations_global_hour:
                return Refusal("escalation_ceiling", self._global[0] + ESCALATION_WINDOW - now)
            self._global.append(now)
            self._escalations.pop(key, None)  # re-insert so the dict stays ordered by last count
            self._escalations[key] = [*times, now]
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
            self._peer_of.clear(), self._per_peer.clear(), self._escalations.clear(), self._global.clear()

    def _drop(self, call_id: str) -> None:
        self._joined.discard(call_id)
        entry = self._live.pop(call_id, None)
        if entry and self._per_client[entry[1]] == 1:
            del self._per_client[entry[1]]
        elif entry:
            self._per_client[entry[1]] -= 1
        if (peer := self._peer_of.pop(call_id, None)) is not None:
            self._per_peer[peer] -= 1
            if not self._per_peer[peer]:
                del self._per_peer[peer]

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
