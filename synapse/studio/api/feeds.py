"""Server-sent event feeds for two console screens that used to poll: a builder chat session and a version's gate.

An event carries ids and state only (a message id and role, a gate status and its version): the screen reads the content
again through the normal routes, which authorise and mask it. Each feed ends by itself after MAX_S with `bye` so a client
reconnects (the chat resumes from Last-Event-ID); a closed session, a revoked admin or a settled-then-gone gate end it too.

shortcut: a feed reads the store every TICK_S instead of being woken by a write, because the writers (the assistant worker
and the gate runner) are other requests or processes. Upgrade to an in-process wake when the tick cost shows up."""
import asyncio
import json
import threading
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse

from synapse.studio.api import assistant as assistant_api
from synapse.studio.api import lifecycle as lifecycle_api
from synapse.studio.api.errors import ApiError
from synapse.studio.assistant.tools import current_role

TICK_S = 1.0
PING_S = 15.0
MAX_S = 300.0
CATCHUP = 100  # messages read per store call while a reconnecting client catches up
SETTLED = ("passed", "failed")  # anything else a gate reports is still on its way


class Slots:
    """Open feeds per user and in all. `take` raises 429 at a cap and returns the one-shot release of its slot."""

    def __init__(self, per_user: int, total: int):
        self._max_user, self._max_total, self._open, self._lock = per_user, total, {}, threading.Lock()

    @property
    def total(self) -> int:
        with self._lock:
            return sum(self._open.values())

    def count(self, user: str) -> int:
        with self._lock:
            return self._open.get(user, 0)

    def take(self, user: str) -> Callable[[], None]:
        with self._lock:
            if self._open.get(user, 0) >= self._max_user or sum(self._open.values()) >= self._max_total:
                raise ApiError(429, "rate_limited")
            self._open[user] = self._open.get(user, 0) + 1
        done = threading.Event()

        def release() -> None:
            with self._lock:
                if done.is_set():
                    return
                done.set()
                self._open[user] -= 1
                if not self._open[user]:
                    del self._open[user]
        return release


SLOTS = Slots(per_user=8, total=64)


class Sse(StreamingResponse):
    """The release runs when the response ends for any reason, also when the client left before the first byte."""

    def __init__(self, events: AsyncIterator[str], release: Callable[[], None]):
        super().__init__(events, media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
        self._release = release

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._release()


def frame(event: str, data: dict[str, Any] | None = None, fid: int | None = None) -> str:
    return (f"id: {fid}\n" if fid is not None else "") + f"event: {event}\ndata: {json.dumps(data or {})}\n\n"


def _cursor(raw: str) -> int | None:
    v = raw.strip()
    return min(int(v), 2**62) if v.isascii() and v.isdigit() and len(v) <= 19 else None


def _chat_probe(svc, sid: str, user: str, cursor: int | None, last: dict | None):
    if current_role(svc.roles, user) is None:
        return [frame("revoked")], cursor, last, True
    s = svc.store.session(sid)
    if s is None:
        return [frame("end")], cursor, last, True
    if cursor is None:  # no Last-Event-ID: the client reads the whole chat itself, so only what comes next is an event
        newest = svc.store.messages(sid, limit=1, newest=True).items
        cursor = newest[-1]["id"] if newest else 0
    out, more = [], True
    while more:
        page = svc.store.messages(sid, after=cursor, limit=CATCHUP)
        for m in page.items:
            out.append(frame("message", {"id": m["id"], "role": m["role"]}, m["id"]))
            cursor = m["id"]
        more = page.next is not None
    state = {"status": s.status, "pending": svc.store.has_pending_turn(sid)}
    if state != last:
        out.append(frame("state", state))
    done = s.status != "open"
    return out + [frame("end")] * done, cursor, state, done


async def _run(probe: Callable[[], tuple[list[str], bool]], release: Callable[[], None]) -> AsyncIterator[str]:
    """Probe every TICK_S, ping when quiet, say `bye` at MAX_S. The release runs however the loop ends."""
    start = pinged = time.monotonic()
    try:
        while True:
            out, done = await run_in_threadpool(probe)
            for x in out:
                yield x
            if done:
                return
            now = time.monotonic()
            if now - start >= MAX_S:
                yield frame("bye")
                return
            if out:
                pinged = now
            elif now - pinged >= PING_S:
                pinged = now
                yield ": ping\n\n"
            await asyncio.sleep(TICK_S)
    finally:
        release()


def chat_events(svc, sid: str, user: str, cursor: int | None, release: Callable[[], None]) -> AsyncIterator[str]:
    state = {"cursor": cursor, "last": None}

    def probe():
        out, state["cursor"], state["last"], done = _chat_probe(svc, sid, user, state["cursor"], state["last"])
        return out, done
    return _run(probe, release)


def _gate_probe(store, kind: str, name: str, version: str, state: dict):
    g = store.get_gate(kind, name, version)
    if g is None:
        return [], False
    seen = (g.status, g.report_sha, g.at)
    if seen == state.get("seen"):
        return [], False
    event = "gate.settled" if g.status in SETTLED else "gate.progress" if state.get("seen") else "gate.started"
    state["seen"] = seen
    return [frame(event, {"version": version, "status": g.status})], False


def gate_events(store, kind: str, name: str, version: str, release: Callable[[], None]) -> AsyncIterator[str]:
    state: dict = {}
    return _run(lambda: _gate_probe(store, kind, name, version, state), release)


def assistant_events(call):
    sid = call.path["sid"]
    s = assistant_api._mine(call, sid)
    release = SLOTS.take(call.subject.user)
    try:
        cursor = _cursor(call.request.headers.get("last-event-id", ""))
        return Sse(chat_events(assistant_api._svc(call), s.id, s.user, cursor, release), release)
    except BaseException:
        release()
        raise


def gate_feed(call):
    call.authorize()
    v = lifecycle_api._version_or_404(call)
    release = SLOTS.take(call.subject.user)
    return Sse(gate_events(call.studio.store, v.kind, v.name, v.version, release), release)


HANDLERS = {"assistant_events": assistant_events, "lc_gate_events": gate_feed}
