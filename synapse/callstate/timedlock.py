"""Call-state's one app lock with its measurements: how long each take waited and held it, by the route that took it, plus the
gate and thread-pool numbers that tell a lock queue from a starved pool (reports/synapse-callstate-concurrency-design.md)."""
import contextvars
import threading
import time
from contextlib import contextmanager

import anyio.to_thread

from synapse import otel

BACKGROUND, UNROUTED = "background", "unrouted"
SITE_KEY, OUTCOME_KEY, ACTION_KEY = "synapse.lock.site", "synapse.lock.outcome", "synapse.gate.action"
DONE = "synapse.request_done"
_scope: contextvars.ContextVar[dict | None] = contextvars.ContextVar("callstate_scope", default=None)


class SiteScope:
    """Pure ASGI middleware: keeps the request's scope where the lock can read the route the router matched later.
    Threadpool hops copy the context, so a sync route's lock takes see it too. A task or thread that outlives the request
    inherits the scope, so the middleware marks it done and that work is labelled background."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        token = _scope.set(scope)
        try:
            await self.app(scope, receive, send)
        finally:
            scope[DONE] = True
            _scope.reset(token)


def label(scope: dict | None) -> str:
    """A route template ("POST /calls/{call_id}/partial"), so the label set is the route table, never a call id."""
    if scope is None or scope.get(DONE):
        return BACKGROUND
    route = scope.get("route")
    return f"{scope['method']} {route.path}" if route is not None else UNROUTED


def site() -> str:
    return label(_scope.get())


def _observe_wait(seconds: float, scope: dict | None, outcome: str) -> None:
    otel.observe(__name__, "synapse.callstate.lock_wait", seconds, {SITE_KEY: label(scope), OUTCOME_KEY: outcome},
                 unit="s", buckets=otel.FAST_BUCKETS)


class WaitTimedRLock:
    """The app's one lock, an RLock that counts each wait and each hold.

    wait: from the first failed try to the grant (or to the timeout, outcome "timeout"). Only a take that could not start at once
    has one. hold: from the grant to the outermost release; the wait is not part of it, a re-entrant take counts once, and its
    count is the take rate. Nothing but clock reads and a reference to the request scope runs while the lock is held: the label
    is built and both metrics are recorded after the release. A timed-out wait holds nothing, so it records at once."""

    def __init__(self):
        self._lock = threading.RLock()
        self._depth, self._scope, self._wait, self._t0 = 0, None, None, 0.0  # touched only by the owner

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        started = None
        if not self._lock.acquire(False):
            if not blocking:
                return False
            started = time.perf_counter()
            if not self._lock.acquire(True, timeout):
                _observe_wait(time.perf_counter() - started, _scope.get(), "timeout")
                return False
        self._depth += 1
        if self._depth == 1:
            self._scope, self._t0 = _scope.get(), time.perf_counter()
            self._wait = None if started is None else self._t0 - started
        return True

    __enter__ = acquire

    def release(self) -> None:
        if not self._lock._is_owned():
            self._lock.release()  # raises the RLock's own error; no state changed
        self._depth -= 1
        if self._depth:
            self._lock.release()
            return
        scope, wait, held = self._scope, self._wait, time.perf_counter() - self._t0
        self._scope = self._wait = None
        self._lock.release()
        if wait is not None:
            _observe_wait(wait, scope, "got")
        otel.observe(__name__, "synapse.callstate.lock_hold", held, {SITE_KEY: label(scope)}, unit="s", buckets=otel.FAST_BUCKETS)

    def __exit__(self, *exc) -> None:
        self.release()

    def _is_owned(self) -> bool:
        return self._lock._is_owned()


@contextmanager
def gate_time(action: str):
    """Times a gate from its start to `done()` (the point it yields to the handler), or to its exit when it refuses first."""
    started, open_ = time.perf_counter(), [True]

    def done() -> None:
        if open_[0]:
            open_[0] = False
            otel.observe(__name__, "synapse.callstate.gate_duration", time.perf_counter() - started, {ACTION_KEY: action},
                         unit="s", buckets=otel.FAST_BUCKETS)

    try:
        yield done
    finally:
        done()


def register_pool_gauges() -> None:
    """Call inside the running loop: anyio's default limiter (the one sync routes and to_thread use) is per loop."""
    limiter = anyio.to_thread.current_default_thread_limiter()
    otel.gauge(__name__, "synapse.callstate.threadpool.borrowed", lambda: limiter.borrowed_tokens, unit="{thread}")
    otel.gauge(__name__, "synapse.callstate.threadpool.capacity", lambda: limiter.total_tokens, unit="{thread}")
    otel.gauge(__name__, "synapse.callstate.threads", threading.active_count, unit="{thread}")
