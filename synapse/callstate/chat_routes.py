"""The worker's chat reads: a long-poll for the caller's messages and an ack of how far it has taken them. Uses only Ctx.

A chat call has no participant sid (the caller never joins the room), so these routes check the worker token only."""
import asyncio
import base64
import contextlib
import json
import time

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from synapse.workers.escalation_lines import ESCALATION

from .ctx import Ctx
from .staff import ended_reason, live
from .transcript import kept_numbers, mask

PING_S = 15.0  # tests shorten these
EXPIRE_S = 5.0  # the stream asks for the call's lazy flow expiry (a write) this often; the polls between read a snapshot
POLL_S = 0.5  # shortcut: the stream polls the call snapshot; a push from the transcript write when polling cost matters
_ROLE = {"caller": "caller", "agent": "assistant", "person": "person"}
MAX_STREAMS = 4  # open streams per call
JOIN_HOLD_S = 5.0  # longest a person's join waits for the worker's accepted line; a worker that never says it does not hide the person
_JOIN_LINES = frozenset({ESCALATION["accepted"], ESCALATION["taken_over"]})


class _Released(StreamingResponse):
    """A stream that frees its slot when the response ends, even when the client left before its generator started."""

    def __init__(self, release, *a, **kw):
        super().__init__(*a, **kw)
        self.release = release

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.release()


def _frame(event: str, data: dict, id_: int | None = None) -> str:
    return f"event: {event}\n" + (f"id: {id_}\n" if id_ is not None else "") + f"data: {json.dumps(data)}\n\n"


async def stream(ctx: Ctx, call_id: str, after: int):
    """SSE frames: the final transcript lines after `after`, then new ones as they land; the call's state when it changes
    (once after the replay); a ping comment when idle; the stream ends after the `ended` state. While the call is live,
    `partial` (a line still being spoken, masked) and `speaking` frames when they change; they carry no id, since a
    reconnect gets the current ones again."""
    sent, state, last, shown = set(), None, time.monotonic(), {}
    ev = asyncio.Event()
    me = (asyncio.get_running_loop(), ev)
    ctx.store.watch_events(call_id, me)  # a new row of this call (a line, a partial, the end) wakes the stream at once
    try:
        async for frame in _frames(ctx, call_id, after, sent, shown, ev):
            yield frame
    finally:
        ctx.store.unwatch_events(call_id, me)


async def _frames(ctx: Ctx, call_id: str, after: int, sent: set, shown: dict, ev: asyncio.Event):
    state, last, expired = None, time.monotonic(), None
    mark, held = 0, None  # transcript length while no person was live; when a join was first held back
    while True:
        ev.clear()
        due = expired is None or time.monotonic() - expired >= EXPIRE_S
        call = await asyncio.to_thread(ctx.fresh if due or ctx.snapshot is None else ctx.snapshot, call_id)
        if due:
            expired = time.monotonic()
        secrets = (call.get("keypad_token", ""), call.get("worker_token", ""))
        for l in call.get("transcript") or []:
            if l["seq"] > after and l.get("final", True) and l["seq"] not in sent and l.get("who") in _ROLE:
                sent.add(l["seq"])
                yield _frame("message", {"seq": l["seq"], "role": _ROLE[l["who"]], "text": mask(l["text"], secrets, keep=kept_numbers(l)), "ts": l["at"],
                                          **({"seg": l["seg"]} if l.get("seg") else {}), **({"truncated": True} if l.get("truncated") else {})}, l["seq"])
        channel = call.get("channel", "voice")
        tier = getattr(call.get("record"), "tier", "unverified")  # the page words the verification from this
        cid = call.get("customer_id")  # the call's own customer, never anything from the request; read fresh so an erase shows at once
        voice = await asyncio.to_thread(ctx.voice_status, cid) if ctx.voice_status and cid else None
        ask = call.get("chat_expect")  # the secret the worker is waiting for: the page opens its form from this
        ask = ask["kind"] if ask and ctx.clock() < ask["until"] else None
        person = await asyncio.to_thread(ctx.person_state, call_id) if ctx.person_state and call["state"] != "ended" else None
        lines = call.get("transcript") or []
        if person != "person_joined" or state is None or state[0] == "person_joined":
            mark, held = len(lines), None
        elif not any(l.get("who") == "agent" and l.get("text") in _JOIN_LINES for l in lines[mark:]):
            # a chat person is live at accept (or take-over), before the worker posts its line saying so: the page shows that line first
            held = held or time.monotonic()
            if time.monotonic() - held < JOIN_HOLD_S:
                person = state[0]
        now =("ended" if call["state"] == "ended" else person
               or ("voice_leg" if channel == "chat+voice" else "ai"), channel, tier, voice, ask)
        if now != state:
            was, state = state and state[4], now
            yield _frame("state", {"state": now[0], "channel": channel, "verification": tier, **({"voice_status": voice} if voice else {}), **({"expect": ask} if ask or was else {}), **({"reason": ended_reason(call) or "hangup"} if now[0] == "ended" else {})})
        if now[0] == "ended":
            return
        snap = await asyncio.to_thread(live, ctx, call_id, secrets)
        for p in snap["partials"]:
            if p["who"] in _ROLE and shown.get(("p", p["who"])) != (p["seg"], p["rev"]):
                shown[("p", p["who"])] = (p["seg"], p["rev"])
                yield _frame("partial", {"role": _ROLE[p["who"]], **{k: p[k] for k in ("seg", "rev", "text", "held")}})
        for who, on in snap["speaking"].items():
            if who in _ROLE and shown.get(("s", who)) != on:
                shown[("s", who)] = on
                yield _frame("speaking", {"role": _ROLE[who], "on": on})
        try:  # a row wakes it; POLL_S still bounds what has no row (the person state, the voice status)
            await asyncio.wait_for(ev.wait(), POLL_S)
        except asyncio.TimeoutError:
            pass
        if time.monotonic() - last >= PING_S:
            last = time.monotonic()
            yield ": ping\n\n"


class AckBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    upto: int = Field(ge=0, le=2**62)


def router(ctx: Ctx) -> APIRouter:
    r = APIRouter()
    open_streams: dict[str, int] = {} if ctx.chat_streams is None else ctx.chat_streams  # per call; chat_stream is async so only the event loop touches it

    def with_raw(call_id, rows):
        """A row the caller typed as a secret carries `secret` (its kind) and `raw` while the memory slot lives (until ack, the
        ask's expiry or the call's end). The stored text is only the placeholder."""
        raw = ctx.chat_raw or {}
        now = ctx.clock()
        for row in rows:
            if (slot := raw.get((call_id, row["id"]))) and slot[2] > now:
                row["secret"] = slot[0]
                if isinstance(slot[1], bytes):  # a spoken answer: the gate transcribes it
                    row["audio"] = base64.b64encode(slot[1]).decode()
                else:
                    row["raw"] = slot[1]
        return rows

    @r.get("/calls/{call_id}/chat/inbound")
    async def inbound(call_id: str, request: Request, after: int = Query(0, ge=0, le=2**62), wait: float = Query(0, ge=0, le=25),
                      authorization: str = Header(""), _gate=ctx.gate("call.chat_read")):
        def ended():  # once no row is left, an ended call answers 409, as the ack does: the worker's reader then ends its job
            if ctx.worker_call(call_id, authorization)["state"] == "ended":
                raise HTTPException(409, "call ended")
        ctx.worker_call(call_id, authorization)
        # a worker claiming another agent than the active one (resume, swap window) gets the placeholder text, never the secret
        plain = request.scope.get("state", {}).get("redact_secrets")
        def locked():  # not between a secret row's insert and its raw slot (the message route holds the lock for both)
            with ctx.store.lock, ctx.raw_lock or contextlib.nullcontext():  # store lock first: the message route takes it (mutate) before raw_lock
                return ctx.store.inbound_after(call_id, after) if plain else with_raw(call_id, ctx.store.inbound_after(call_id, after))
        read = lambda: asyncio.to_thread(locked)
        if rows := await read():  # rows first: a message stored before the end still reaches the worker
            return rows
        ended()
        if not wait:
            return rows
        ev = asyncio.Event()
        me = (asyncio.get_running_loop(), ev)
        ctx.store.watch_inbound(call_id, me)  # registered before the re-read: an insert (or the end) in between is not missed
        try:
            ended()
            if not (rows := await read()):
                try:
                    await asyncio.wait_for(ev.wait(), wait)
                except asyncio.TimeoutError:
                    pass
                if not (rows := await read()):
                    ended()  # the end wakes the poll too (finish in app.py)
        finally:
            ctx.store.unwatch_inbound(call_id, me)
        return rows

    @r.post("/calls/{call_id}/chat/inbound/ack", status_code=204)
    def ack(call_id: str, body: AckBody, authorization: str = Header(""), _gate=ctx.gate("call.chat_ack")):
        ctx.worker_call(call_id, authorization)
        with ctx.mutate(call_id) as call:
            if call["state"] == "ended":
                raise HTTPException(409, "call ended")
            # clamped to the newest stored message: an ack past it must not swallow a message that has not arrived
            call["chat_consumed"] = max(call.get("chat_consumed", 0), min(body.upto, ctx.store.last_inbound(call_id)))
        with ctx.raw_lock or contextlib.nullcontext():  # the message route's TTL sweep iterates the same dict
            for k in [k for k in (ctx.chat_raw or {}) if k[0] == call_id and k[1] <= body.upto]:
                del ctx.chat_raw[k]
        return Response(status_code=204)

    def slot(call_id: str):
        """One stream's release: run by its generator's end or its response's end, whichever comes first, once."""
        held = [True]

        def release():
            if held and held.pop():
                if open_streams[call_id] <= 1:
                    del open_streams[call_id]
                    if ctx.chat_left is not None:
                        ctx.chat_left[call_id] = ctx.clock()
                else:
                    open_streams[call_id] -= 1
        return release

    async def counted(call_id: str, after: int, release):
        try:
            async for f in stream(ctx, call_id, after):
                yield f
        finally:
            release()

    @r.get("/calls/{call_id}/chat/stream")
    async def chat_stream(call_id: str, last_event_id: str = Header(""), _gate=ctx.caller_gate("call.chat_stream")):
        await asyncio.to_thread(ctx.fresh, call_id)  # 404 for an unknown call; a voice call streams its transcript too
        v = last_event_id.strip()
        after = (2**62 if len(v) > 19 else min(int(v), 2**62)) if v.isascii() and v.isdigit() else -1  # no int() of a huge string; no id replays from the first line, which is seq 0
        if open_streams.get(call_id, 0) >= MAX_STREAMS:
            raise HTTPException(429, "too many open streams")
        open_streams[call_id] = open_streams.get(call_id, 0) + 1
        if ctx.chat_left is not None:
            ctx.chat_left.pop(call_id, None)
        release = slot(call_id)
        return _Released(release, counted(call_id, after, release), media_type="text/event-stream",
                         headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    return r
