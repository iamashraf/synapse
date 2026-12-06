"""A circuit breaker per connector (key "connector:<id>"), held by call-state: LiveKit runs one job per process, so a breaker
in the worker would reset on every call. Memory only: a restart starts closed, which fails open by design.

Closed: `fails` reported failures in a row inside `window` seconds, from at least MIN_CALLS calls, open it (the per-call cap
equals `fails`, so one caller alone must never pause a connector for everyone). Open: every call is refused for `open_for`
seconds. Half open: then one call (the probe) may go; only the probe's report closes it (ok) or opens it again, and a failed
probe from a call that helped open it does not (it frees the slot for another call). A probe
whose report never comes frees its slot after another `open_for` seconds, so a lost report never keeps it open forever.

A report counts only against a grant: each allowed gate grants its call one report for that key, matched by the gate's
request id, so a buggy or repeating worker cannot open a breaker for everyone and one call's tool calls never use up each
other's grants. Grants older than `grant_ttl` are dropped (a report that never came)."""
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Literal

State = Literal["closed", "open", "half_open"]
MIN_CALLS = 2  # distinct calls among the failures that open a breaker


@dataclass
class _Key:
    fails: deque = field(default_factory=deque)  # (time, call id) of the failures in a row
    opened_at: float | None = None
    opened_by: frozenset = frozenset()  # the calls whose failures opened it
    probe: tuple[str, float, str] | None = None  # (call id, when, request id) of the gate let through while half open


class Breaker:
    def __init__(self, clock=time.monotonic, *, fails=5, window=60.0, open_for=30.0, grant_ttl=120.0):
        self.clock, self.fails, self.window, self.open_for, self.grant_ttl = clock, fails, window, open_for, grant_ttl
        self._keys: dict[str, _Key] = {}
        self._grants: dict[tuple[str, str], deque] = {}  # (call id, key) -> (time, request id) of the gates not yet reported
        self._log: deque = deque(maxlen=10_000)  # (time, ok) of every accepted report, for the failure-rate alert
        self._lock = threading.Lock()

    def _state(self, k: _Key, now: float) -> State:
        if k.opened_at is None:
            return "closed"
        return "open" if now - k.opened_at < self.open_for else "half_open"

    def state(self, key: str) -> State:
        with self._lock:
            return self._state(self._keys.get(key) or _Key(), self.clock())

    def states(self) -> dict[str, State]:
        with self._lock:
            now = self.clock()
            return {key: self._state(k, now) for key, k in self._keys.items()}

    def allow(self, key: str, call_id: str, req: str = "") -> Literal["closed", "probe"] | None:
        """None: refused (open, or a probe is out). "probe": this call is the half-open probe. Each allow grants one report."""
        with self._lock:
            now = self.clock()
            self._prune(now)
            k = self._keys.setdefault(key, _Key())
            s = self._state(k, now)
            if s == "open":
                return None
            if s == "half_open":
                if k.probe is not None and now - k.probe[1] < self.open_for:
                    return None
                k.probe = (call_id, now, req)
            self._grants.setdefault((call_id, key), deque()).append((now, req))
            return "closed" if s == "closed" else "probe"

    def record(self, key: str, call_id: str, ok: bool, cancelled: bool = False, req: str = "") -> tuple[bool, Literal["opened", "closed"] | None]:
        """(accepted, state change). A report with no grant for its request id is not accepted. While open or half open only
        the probe's counts. cancelled (no verdict on the host: a barge-in, or a gate whose answer never came back): the grant is
        used up and nothing is counted; a probe's slot is freed."""
        with self._lock:
            now = self.clock()
            self._prune(now)
            g = self._grants.get((call_id, key))
            mine = next((x for x in g or () if x[1] == req), None)
            if mine is None:
                return False, None
            g.remove(mine)
            if not g:
                del self._grants[(call_id, key)]
            k = self._keys.setdefault(key, _Key())
            is_probe = k.probe is not None and k.probe[0] == call_id and k.probe[2] == req
            if cancelled:  # a barge-in must not open a healthy connector's breaker
                if is_probe:
                    k.probe = None
                return True, None
            self._log.append((now, ok))
            if k.opened_at is not None:
                if not is_probe:  # a late report from before it opened, or not the probe
                    return True, None
                k.probe = None
                if ok:
                    k.opened_at, k.opened_by = None, frozenset()
                    k.fails.clear()
                    return True, "closed"
                if call_id in k.opened_by:  # the same caller cannot keep it open alone: the slot goes to another call
                    return True, None
                k.opened_at = now
                return True, "opened"
            if ok:
                k.fails.clear()
                return True, None
            k.fails.append((now, call_id))
            while k.fails and now - k.fails[0][0] > self.window:
                k.fails.popleft()
            callers = frozenset(c for _, c in k.fails)
            if len(k.fails) >= self.fails and len(callers) >= MIN_CALLS:
                k.opened_at, k.probe, k.opened_by = now, None, callers
                k.fails.clear()
                return True, "opened"
            return True, None

    def recent(self, window: float) -> tuple[int, int]:
        """(reports, failed) accepted in the last `window` seconds, over every connector."""
        with self._lock:
            now = self.clock()
            got = [ok for t, ok in self._log if now - t <= window]
            return len(got), got.count(False)

    def _prune(self, now: float) -> None:
        for gk in [gk for gk, g in self._grants.items() if now - g[-1][0] > self.grant_ttl]:
            del self._grants[gk]
