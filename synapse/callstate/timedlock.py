"""Call-state's one app lock with its measurements: how long each take waited and held it, by the route that took it, plus the
gate and thread-pool numbers that tell a lock queue from a starved pool (reports/synapse-callstate-concurrency-design.md)."""
import contextvars
import threading
import time
from contextlib import contextmanager

import anyio.to_thread

from synapse import otel

BACKGROUND, UNROUTED = "background", "unrouted"
SITE_KEY, ACTION_KEY = "synapse.lock.site", "synapse.gate.action"
_scope: contextvars.ContextVar[dict | None] = contextvars.ContextVar("callstate_scope", default=None)


class SiteScope:
    """Pure ASGI middleware: keeps the request's scope where the lock can read the route the router matched later.
    Threadpool hops copy the context, so a sync route's lock takes see it too."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        token = _scope.set(scope)
        try:
            await self.app(scope, receive, send)
        finally:
            _scope.reset(token)


def site() -> str:
    """A route template ("POST /calls/{call_id}/partial"), so the label set is the route table, never a call id."""
    if (scope := _scope.get()) is None:
        return BACKGROUND
    route = scope.get("route")
    return f"{scope['method']} {route.path}" if route is not None else UNROUTED


class WaitTimedRLock:
    """The app's one lock, an RLock that counts each wait and each hold. An acquire that cannot take it at once records how long it
    waited (synapse.callstate.lock_wait). The outermost release records the hold (synapse.callstate.lock_hold), so a re-entrant
    take counts once; its count is the take rate. Both carry the site. A free lock costs one method call and no clock read on the
    wait path; the hold is recorded after the lock is released."""

    def __init__(self):
        self._lock = threading.RLock()
        self._depth, self._site, self._t0 = 0, BACKGROUND, 0.0  # touched only by the owner

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        if not self._lock.acquire(False):
            if not blocking:
                return False
            started = time.perf_counter()
            got = self._lock.acquire(True, timeout)
            otel.observe(__name__, "synapse.callstate.lock_wait", time.perf_counter() - started, {SITE_KEY: site()},
                         unit="s", buckets=otel.FAST_BUCKETS)
            if not got:
                return False
        self._depth += 1
        if self._depth == 1:
            self._site, self._t0 = site(), time.perf_counter()
        return True

    __enter__ = acquire

    def release(self) -> None:
        if not self._lock._is_owned():
            self._lock.release()  # raises the RLock's own error; no state changed
        self._depth -= 1
        if self._depth:
            self._lock.release()
            return
        where, held = self._site, time.perf_counter() - self._t0
        self._lock.release()
        otel.observe(__name__, "synapse.callstate.lock_hold", held, {SITE_KEY: where}, unit="s", buckets=otel.FAST_BUCKETS)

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
