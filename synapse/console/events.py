"""The event hub: a gateway-owned ring of events with increasing integer ids, a poller that reads call-state's
event log (S3) from its own cursor, and per-stream subscribers.

Call-state's `seq` is only this poller's cursor. Ids on the wire are the hub's. Call-state down never closes a
stream: the poller logs one line per failure and backs off (capped); streams just stay quiet.
"""
import asyncio
import json
import logging
import threading
import time
from collections import deque
from typing import NamedTuple

from pydantic import ValidationError

from .authz import authorize
from .callstate_client import CallState, NotConfigured
from .errors import ApiError
from . import masking
from synapse.ids import HEX32 as CALL_ID

log = logging.getLogger("synapse.console")
WATCH_KINDS = ("presence", "queue.counts", "alert.raised", "alert.cleared")  # supervisor-only, ids and counts
ALERT_EVERY = 5.0  # seconds between alert checks, and only while someone is streaming
CALL_KINDS = ("call.started", "call.step", "call.transcript", "call.transcript_cut", "call.ended", "escalation")
LIVE_PER_SESSION, LIVE_TOTAL = 4, 100  # followed-call views: their own budget, apart from /api/events
LIVE_KINDS = ("call.transcript_partial", "call.speaking")  # per-call live view only: never in the ring, never on /api/events


class Event(NamedTuple):
    id: int | None  # None: a per-stream reset, not part of the ring
    kind: str
    data: dict


class Subscriber:
    """A bounded queue of frames for one stream. Overflow drops the backlog, queues one reset and closes."""

    def __init__(self, size: int, last_id: int = -1):
        self.size, self.last_id, self.closed = size, last_id, False
        self.call_id: str | None = None  # a live view of one call: it also gets that call's LIVE_KINDS
        self.frames: list[Event] = []
        self.wake = asyncio.Event()

    def put(self, id, kind, data) -> None:
        if self.closed or id <= self.last_id:
            return
        self.last_id = id
        if len(self.frames) >= self.size:
            self.frames, self.closed = [Event(None, "reset", {})], True
        else:
            self.frames.append(Event(id, kind, data))
        self.wake.set()

    def drain(self) -> list[Event]:
        out, self.frames = self.frames, []
        return out


def visible(user, kind: str, data: dict) -> bool:
    """Which events a role may see. Fails closed: an agent sees a call event only when it names that agent as owner
    (call-state carries no owner today, so an agent sees none); an unknown kind is never shown."""
    if kind == "reset":
        return True
    if kind in CALL_KINDS:
        if authorize(user, "calls.watch").allowed:
            return True
        return data.get("owner_id") is not None and data.get("owner_id") == user.id
    if kind in WATCH_KINDS:
        return authorize(user, "calls.watch").allowed
    if kind == "flow.published":
        return authorize(user, "flows.read").allowed
    if kind == "line.bound":
        return authorize(user, "lines.read").allowed
    return False


class Lease:
    """One stream slot. release() is idempotent, so it can run from the generator's finally and from the response's
    background task: a stream whose generator never starts still gives its slot back, and never twice."""

    def __init__(self, hub, sid: str):
        self.hub, self.sid, self.done = hub, sid, False

    def release(self) -> None:
        if not self.done:
            self.done = True
            self.hub.release(self.sid)


class EventHub:
    def __init__(self, client: CallState | None, models, *, ring_size=1000, queue_size=256, max_streams=3, max_total=50,
                 poll_interval=1.0, backoff_cap=10.0, long_poll: float = 0.0):
        self.client, self.m = client, models
        self.long_poll = long_poll  # seconds call-state may hold a feed read open for a new row (0: a plain poll)
        self.ring: deque[Event] = deque(maxlen=ring_size)
        self.max_total = max_total
        self.queue_size, self.max_streams, self.poll_interval, self.backoff_cap = queue_size, max_streams, poll_interval, backoff_cap
        self.next_id, self.cursor, self.backoff, self.fails = 1, None, 0.0, 0
        # why live calls are unavailable, None while fine: "missing" or "rejected" (staff secret) or "down"
        self.cause = None if client is not None and getattr(client, "configured", True) else "missing"
        self.subs: set[Subscriber] = set()
        self.alert_ids: set[str] | None = None  # None until the first look; that look publishes nothing
        self.alert_at = float("-inf")
        self.streams: dict[str, int] = {}
        self.lock = threading.Lock()
        self.loop, self.task = None, None

    # ---- ring ----------------------------------------------------------------------------------------------------
    def publish(self, kind: str, data: dict) -> int:
        data = masking.mask_value(data)
        with self.lock:  # scheduled under the lock: delivery keeps id order, or a subscriber's dedup drops the earlier id
            ev = Event(self.next_id, kind, data)
            self.next_id += 1
            self.ring.append(ev)
            loop = self.loop
            if loop is not None and loop.is_running():
                loop.call_soon_threadsafe(self._deliver, ev)
            else:
                self._deliver(ev)
        # ids only, never content
        log.info(json.dumps({"event": "hub_emit", "kind": kind, "call_id": data.get("id") if kind in CALL_KINDS else None,
                             "event_id": ev.id}))
        return ev.id

    def publish_live(self, kind: str, data: dict) -> int:
        """A partial or who is speaking: masked, given an id from the same counter, delivered only to the live views of
        its call. Never kept in the ring, so it can never push a final out of a replay and never reaches /api/events."""
        data = masking.mask_value(data)
        with self.lock:  # scheduled under the lock, as in publish
            ev = Event(self.next_id, kind, data)
            self.next_id += 1
            loop = self.loop
            deliver = lambda: [s.put(ev.id, ev.kind, ev.data) for s in list(self.subs) if s.call_id == data.get("id")]  # noqa: E731
            if loop is not None and loop.is_running():
                loop.call_soon_threadsafe(deliver)
            else:
                deliver()
        return ev.id

    def _deliver(self, ev: Event) -> None:
        for s in list(self.subs):
            s.put(ev.id, ev.kind, ev.data)

    def _since(self, last):
        if last is None:
            return [], False
        newest = self.next_id - 1
        oldest = self.ring[0].id if self.ring else newest + 1
        if last < oldest - 1 or last > newest:
            return [], True
        return [e for e in self.ring if e.id > last], False

    def since(self, last: int | None) -> tuple[list[Event], bool]:
        with self.lock:
            return self._since(last)

    def subscribe(self, last, invalid: bool = False) -> tuple[Subscriber, list[Event], bool]:
        """Register and read the replay in one step, so no event is missed or doubled. `invalid`: an unreadable id."""
        self.loop = self.loop or asyncio.get_running_loop()
        with self.lock:
            replay, reset = self._since(last)
            reset = reset or invalid
            sub = Subscriber(self.queue_size, self.next_id - 1)
            self.subs.add(sub)
        return sub, replay, reset

    def unsubscribe(self, sub: Subscriber) -> None:
        self.subs.discard(sub)

    def acquire(self, sid) -> None:
        """A slot of the session's pool: /api/events keys by sid, a live view by ("live", sid), each with its own limits."""
        live = isinstance(sid, tuple)
        cap, total = (LIVE_PER_SESSION, LIVE_TOTAL) if live else (self.max_streams, self.max_total)
        with self.lock:
            if self.streams.get(sid, 0) >= cap or sum(v for k, v in self.streams.items() if isinstance(k, tuple) == live) >= total:
                raise ApiError(429, "too_many_streams", "This session already has the most live streams it can have.")
            self.streams[sid] = self.streams.get(sid, 0) + 1

    def lease(self, sid: str, live: bool = False) -> "Lease":
        key = ("live", sid) if live else sid
        self.acquire(key)
        return Lease(self, key)

    def release(self, sid) -> None:
        with self.lock:
            if self.streams.get(sid, 0) <= 1:
                self.streams.pop(sid, None)
            else:
                self.streams[sid] -= 1

    # ---- poller --------------------------------------------------------------------------------------------------
    async def poll_once(self) -> None:
        if self.client is None:
            return
        try:
            wait = {"wait": self.long_poll} if self.long_poll and self.cursor is not None else {}
            r = await self.client.events(self.cursor, **wait)
            items, gap = r.get("items", []), bool(r.get("gap", False))
            nxt = int(r["next"]) if r.get("next") is not None else self.cursor
            if not isinstance(items, list):
                raise ValueError("items")
        except Exception as e:
            self.backoff = min(self.backoff_cap, max(1.0, self.backoff * 2))
            log.warning(json.dumps({"event": "poll_failed", "error_type": type(e).__name__, "retry_in": self.backoff}))
            self.fails += 1
            if self.fails >= 3:  # visible on the wall: one reset so UIs refetch, and the list routes answer 503
                first = self.cause is None
                self.cause = e.reason if isinstance(e, NotConfigured) else "down"
                if first:
                    self.publish("reset", {})
            return
        self.backoff, self.fails = 0.0, 0
        if self.cause is not None and getattr(self.client, "configured", True):
            self.cause = None
            self.publish("reset", {})
        if self.cursor is None:
            self.cursor = nxt
            return
        if nxt is None:
            return
        if gap:
            self.publish("reset", {})
        else:
            for item in items:
                await self._relay(item)
        self.cursor = nxt
        await self.check_alerts()

    def _relay_staff(self, kind: str, d: dict) -> None:
        """Call-state's presence and queue events become the SPA's: ids, a state name and a count, nothing else."""
        if kind == "presence":
            state = "on_call" if d["state"] == "reserved" else d["state"]
            if state in ("ready", "not_ready", "on_call", "offline"):  # wrap_up has no live value: the poll shows it
                self.publish("presence", {"userId": d["user"], "presence": state})
        else:
            self.publish("queue.counts", {"queue": d["qid"], "waiting": d["queued"]})

    async def check_alerts(self) -> None:
        """Diff the alert ids since the last look and publish what was raised and cleared. Cheap by design: one read
        every ALERT_EVERY seconds, and none while nobody is streaming."""
        now = time.monotonic()
        if not self.subs or now - self.alert_at < ALERT_EVERY or not hasattr(self.client, "monitor"):
            return
        self.alert_at = now
        try:
            ids = {a["id"] for a in (await self.client.monitor())["alerts"]}
        except Exception as e:
            log.warning(json.dumps({"event": "alert_poll_failed", "error_type": type(e).__name__}))
            return
        old, self.alert_ids = self.alert_ids, ids
        if old is not None:
            for i in sorted(ids - old):
                self.publish("alert.raised", {"id": i})
            for i in sorted(old - ids):
                self.publish("alert.cleared", {"id": i})

    async def _relay(self, item) -> None:
        try:
            id, kind, d = item["id"], item["kind"], item["data"]
            if kind in ("presence", "queue"):
                if not isinstance(d, dict):
                    raise ValueError("event")
                return self._relay_staff(kind, d)
            if kind in LIVE_KINDS and CALL_ID.fullmatch(id) and isinstance(d, dict):
                m = self.m.PartialEvent if kind == "call.transcript_partial" else self.m.SpeakingEvent
                payload = m.model_validate({**{k: d.get(k) for k in m.model_fields if k not in ("id", "at")}, "id": id, "at": item["at"]},
                                           context={"call_id": id})
                self.publish_live(kind, payload.model_dump())
                return
            if not CALL_ID.fullmatch(id) or kind not in CALL_KINDS or not isinstance(d, dict):
                raise ValueError("event")
            at = item["at"]
            if kind == "call.started":
                call = None
                try:
                    call = await self.client.get_call(id)
                except Exception as e:  # the ring is never blocked: the fields known now, the rest null
                    log.warning(json.dumps({"event": "call_fetch_failed", "error_type": type(e).__name__}))
                call = call or {}
                payload = self.m.CallBase.model_validate({
                    "state": "live", "started_at": at, "trace_id": item.get("trace_id"), **d,
                    **{k: call.get(k) for k in ("step", "step_type", "agent", "tier", "step_entered_at") if k in call},
                    "id": id}, context={"call_id": id})
            elif kind == "call.step":
                payload = self.m.StepEvent.model_validate({"id": id, "at": at, "step": d["step"], "event": d["event"]}, context={"call_id": id})
            elif kind == "call.transcript":
                seq, final = d.get("seq"), d.get("final")  # a bad seq or final is dropped, the line still shows
                payload = self.m.TranscriptEvent.model_validate({
                    "id": id, "at": at, "who": d["who"], "text": d["text"], "channel": d.get("channel"),
                    "seq": seq if type(seq) is int and 0 <= seq <= self.m.SEQ_MAX else None, "final": final if type(final) is bool else None,
                    "seg": d.get("seg"), "truncated": d.get("truncated"), "sources": d.get("sources")},
                    context={"call_id": id})
            elif kind == "call.transcript_cut":
                payload = self.m.TranscriptCutEvent.model_validate({"id": id, "at": at, "who": d["who"], "seq": d["seq"]}, context={"call_id": id})
            elif kind == "escalation":
                payload = self.m.EscalationEvent.model_validate({"id": id, "at": at, **{k: d.get(k) for k in ("qid", "state", "priority", "trigger")}}, context={"call_id": id})
            else:
                payload = self.m.EndedEvent.model_validate({"id": id, "at": at, "reason": d["reason"]}, context={"call_id": id})
        except (KeyError, TypeError, ValueError, ValidationError) as e:
            log.warning(json.dumps({"event": "event_skipped", "error_type": type(e).__name__}))
            return
        self.publish(kind, payload.model_dump())

    async def _run(self) -> None:
        while True:
            try:
                await self.poll_once()
            except Exception as e:  # a bad item or alert check must not end the feed for good: the next poll runs
                self.backoff = min(self.backoff_cap, max(1.0, self.backoff * 2))
                log.error(json.dumps({"event": "poll_crashed", "error_type": type(e).__name__, "retry_in": self.backoff}))
            await asyncio.sleep(max(0.0 if self.long_poll else self.poll_interval, self.backoff))  # a long poll waits upstream

    def start(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)  # noqa: BLE001 _run logs every failure: only this cancel arrives
            self.task = None
        close = getattr(self.client, "aclose", None)
        if close:
            await close()
