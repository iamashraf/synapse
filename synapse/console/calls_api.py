"""Live calls: GET /api/calls, GET /api/calls/{id} and the SSE stream GET /api/events.

Every string that leaves is masked twice (the response models, then the hub or the route). Call-state being down is
503 `dependency_down` with one audit row, never a cached or allowed answer. The call id is checked as 32 hex before
any upstream request.
"""
import asyncio
import hashlib
import json
import logging
import os
import re
import time
from collections import OrderedDict
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response, StreamingResponse
from starlette.background import BackgroundTask
from opentelemetry import context as otel_context
from opentelemetry.propagate import extract
from pydantic import BaseModel, BeforeValidator, Field, ValidationError

from . import events, masking
from synapse.callstate.actions import ACT_NAMES, ACTION_RE as ACTION_PATTERN
from synapse.callstate.refusals import REFUSAL_ACTIONS
from .auth import Subject, audit_off, require, signed_in
from .authz import authorize
from .callstate_client import CallState, CallStateDown, NotConfigured
from .errors import ApiError
from .store import tx
from .throttle import RateLimit
from .tools_api import ToolsConfig, _chain_iter, tail_rows
from .masking import KeptMasked, Masked, PublicValue, safe
from .names import name_persons
from synapse.ids import HEX32 as CALL_ID

log = logging.getLogger("synapse.console")
Id = safe(r"[0-9a-f]{32}")
Stamp = safe(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z", lenient=True)
Name = safe(r"[A-Za-z][A-Za-z0-9_.:-]{0,63}", lenient=True, mask=True)
Reason = safe(r"hangup|caller_left|goodbye|lapse|turn_limit|no_colleague|flow_end|agent_fault|observer_end|staff_end|closed|expired", lenient=True)
TraceId = safe(r"[0-9a-f]{32}", lenient=True)
Sha = safe(r"[0-9a-f]{64}")
Date = safe(r"\d{4}-\d\d-\d\d", lenient=True)
GraphSource = safe(r"flows|studio", lenient=True)
Chan = safe(r"(?=.{1,16}$)[a-z]+(\+[a-z]+)?", lenient=True)
# 2**31-1, not 2**53-1: mask_value does not mask ints, and a 13-19 digit card number fits under 2**53 but not under this
SEQ_MAX = 2 ** 31 - 1
LIVE_FRAMES = ("call.transcript", "call.transcript_cut", "call.transcript_partial", "call.speaking", "call.ended")
LIVE_RECHECK = 10.0
SEEN_MAX = 10_000
Seq = Annotated[int, Field(strict=True, ge=0, le=SEQ_MAX)]
ArgName = safe(r"[a-z_]{1,32}")
ArgValue = safe(r"(?:card|txn)-[0-9]{1,2}|withheld")
MemoryKind = safe(r"[a-z_]{1,20}")
Day = safe(r"\d{4}-\d\d-\d\d", lenient=True)
ModelId = safe(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,79}", lenient=True)  # a configured model id, never caller text
LenientSeq = Annotated[int | None, BeforeValidator(lambda v: v if type(v) is int and 0 <= v <= SEQ_MAX else None)]
LenientBool = Annotated[bool | None, BeforeValidator(lambda v: v if type(v) is bool else None)]
Can = safe(r"[a-z]+\.[a-z]+")
Seg = safe(r"[a-z]{1,16}", lenient=True)  # a live segment id (call-state SEG): letters only, so no digit run is ever in it
READBACK = ("playing", "heard")
Readback = Annotated[Literal["playing", "heard"] | None, BeforeValidator(lambda v: v if isinstance(v, str) and v in READBACK else None)]


@dataclass
class CallsConfig:
    client: CallState | None
    poll_interval: float = 1.0
    ping_interval: float = 15.0
    tick: float = 0.5
    ring_size: int = 1000
    queue_size: int = 256
    max_streams: int = 3
    max_total: int = 50
    backoff_cap: float = 10.0
    long_poll: float = 0.0


class CallBase(BaseModel):
    id: Id
    channel: Chan = None
    line: Name = None
    flow: Name = None
    version: Name = None
    step: Name = None
    step_type: Name = None
    agent: Name = None
    tier: Name = None
    state: Literal["live", "ended"]
    started_at: Stamp = None
    step_entered_at: Stamp = None
    trace_id: TraceId = None
    readback: Readback = None


class CallItem(CallBase):
    can: list[Can]


class Source(BaseModel):
    """A document an agent line cited. Staff screens only: no customer route serves it."""
    document: Masked
    heading_path: Masked
    effective_date: Date = None


Sources = Annotated[list[Source] | None, Field(max_length=6)]


class TranscriptItem(BaseModel):
    at: Stamp = None
    who: Literal["caller", "agent", "system", "person"]
    text: Masked
    flag: None = None
    seq: LenientSeq = None
    truncated: LenientBool = None
    seg: Seg = None
    sources: Sources = None
    person: Name = None  # a person line: the staff id of who held the call (call-state stamps it), shown as a name when the viewer may see it


class PathItem(BaseModel):
    step: Name = None
    event: Name = None
    at: Stamp = None


class GraphRef(BaseModel):
    flow: Name = None
    version: Name = None
    source: GraphSource = None  # where the console reads the version: flows/ or the studio


class MemoryCounts(BaseModel):
    facts: Seq
    open_items: Seq


class CallDetail(CallItem):
    trace_ref: safe(r"trace:[0-9a-f]{32}") | None = None
    trace_url: safe(r"https?://[^\s?#]+") | None = None
    transcript: list[TranscriptItem]
    path: list[PathItem]
    graph_ref: GraphRef | None = None
    ended_reason: Reason = None
    ended_at: Stamp = None
    memory: MemoryCounts | None = None  # counts of what memory gave the call (call-state's recalled_*), never content


ACTION_RE = ACTION_PATTERN.pattern
ActionName = safe(ACTION_RE)  # any tool or act name: runtime-built tools are not a closed list


ACTIONS = ACT_NAMES  # the call-actions view shows real acts only; tool names elsewhere (ActionName) stay open
ActionOutcome = Literal["done", "refused"]


class ActionItem(BaseModel):
    at: Stamp = None
    action: ActionName
    outcome: ActionOutcome


class CallActions(BaseModel):
    call_id: Id
    items: list[ActionItem]
    truncated: bool


RefusalName = Literal[*REFUSAL_ACTIONS]


class RefusalItem(BaseModel):
    at: Stamp = None
    action: RefusalName
    outcome: Literal["refused"]


class CallRefusals(BaseModel):
    call_id: Id
    items: list[RefusalItem]
    truncated: bool


Seconds = Annotated[float, Field(ge=0, le=86400)]
Tokens = Annotated[int, Field(strict=True, ge=0, le=10_000_000)]


class ToolRun(BaseModel):
    name: Name
    s: Seconds
    attempts: int | None = Field(None, ge=0, le=20)
    args: dict[ArgName, bool | ArgValue] | None = Field(None, max_length=8)  # names, flags and the call's handles; else "withheld"
    public: list[PublicValue] | None = Field(None, max_length=8)  # the worker's declared-public values: `result` keeps them; served, as the route validates its own dump again
    result: KeptMasked | None = None  # a public tool's result, masked again; "withheld" for every other tool
    outcome: Name = None
    from_s: Seconds | None = None


class MemorySource(BaseModel):
    kind: MemoryKind
    at: Day = None  # the day the item was saved


class TurnTiming(BaseModel):
    """One agent turn's timings (call-state's `turns`): seconds and token counts only."""
    seq: Seq
    at: Stamp = None
    end_of_turn_s: Seconds | None = None
    first_audio_s: Seconds | None = None
    stt_s: list[Seconds] = Field(max_length=8)
    llm_ttft_s: list[Seconds] = Field(max_length=8)
    tts_ttfb_s: list[Seconds] = Field(max_length=8)
    input_tokens: Tokens | None = None
    cache_read_tokens: Tokens | None = None
    cache_creation_tokens: Tokens | None = None
    output_tokens: Tokens | None = None
    model: ModelId = None  # the voice model of the turn
    cost_usd: float | None = Field(None, ge=0, le=1000)
    tools: list[ToolRun] = Field(default_factory=list, max_length=8)  # each tool run of the turn: seconds and attempts
    memory_sources: list[MemorySource] = Field(default_factory=list, max_length=8)  # each item memory gave the turn: kind and day
    memory_reads: dict[MemoryKind, Annotated[int, Field(ge=0, le=8)]] | None = Field(None, max_length=8)  # items memory gave the turn, by kind


CONTEXT_ACTION = "turn.context"
CONTEXT_KINDS = {"context_budget": "compacted", "summary_failed": "truncated"}
CONTEXT_MAX = 100


class ContextEvent(BaseModel):
    at: Stamp = None
    kind: Literal["compacted", "truncated"]


class CallTurns(BaseModel):
    call_id: Id
    items: list[TurnTiming]
    context: list[ContextEvent] = Field(default_factory=list, max_length=CONTEXT_MAX)


Watched = Literal["guard", "sentiment", "quality"]
WatchValue = Literal["none", "low", "medium", "high", "calm", "frustrated", "angry", "distressed", "ok", "weak"]
Attention = Literal["flag", "angry", "risk"]  # a flag nobody opened since, the caller angry now, a high risk nobody opened


class Finding(BaseModel):
    value: WatchValue
    at: Stamp = None


class WallNote(BaseModel):
    watcher: Watched
    value: WatchValue
    reason: Masked = ""


class WallRow(BaseModel):
    """One call's row on the live wall (call-state's overview.py), for a calls.watch viewer only: the story page's sources."""
    agents: list[Name] = Field(default_factory=list, max_length=8)
    person: bool = False
    mood: list[Literal["calm", "frustrated", "angry", "distressed"]] = Field(default_factory=list, max_length=24)
    worst: dict[Watched, Finding] = Field(default_factory=dict)
    note: WallNote | None = None
    interventions: dict[Literal["coach", "flag", "lock"], Annotated[int, Field(ge=0)]] = Field(default_factory=dict)
    score: int | None = Field(None, ge=1, le=5)
    summary: Masked | None = None
    attention: list[Attention] = Field(default_factory=list)


class CallListItem(CallItem):
    ended_at: Stamp = None
    overview: WallRow | None = None


class CallList(BaseModel):
    items: list[CallListItem]
    next: safe(r"[A-Za-z0-9_-]{1,64}") | None = None


class StepEvent(BaseModel):
    id: Id
    step: Name = None
    event: Name = None
    at: Stamp = None


class TranscriptEvent(BaseModel):
    id: Id
    at: Stamp = None
    who: Literal["caller", "agent", "system", "person"]
    text: Masked
    flag: None = None
    seq: Seq | None = None
    final: bool | None = None
    channel: Chan = None
    seg: Seg = None
    truncated: LenientBool = None
    sources: Sources = None
    person: Name = None  # a person line: the staff id of who held the call (call-state stamps it), shown as a name when the viewer may see it


class PartialItem(BaseModel):
    """A line still being spoken: masked by the worker, by call-state, by this model and again on the wire."""
    who: Literal["caller", "agent", "person"]
    seg: Seg
    rev: Seq
    text: Masked
    held: bool


class PartialEvent(PartialItem):
    id: Id
    at: Stamp = None
    channel: Chan = None


class SpeakingEvent(BaseModel):
    id: Id
    at: Stamp = None
    who: Literal["caller", "agent", "person"]
    on: bool


class LiveSnapshot(BaseModel):
    """The first frame of a live view: the record so far, the current partials and who is speaking."""
    transcript: list[TranscriptItem]
    partials: list[PartialItem]
    speaking: dict[Literal["caller", "agent", "person"], bool]


class TranscriptCutEvent(BaseModel):
    id: Id
    at: Stamp = None
    who: Literal["caller", "agent", "system", "person"]
    seq: Seq


class EndedEvent(BaseModel):
    id: Id
    at: Stamp = None
    reason: Reason = None


class EscalationEvent(BaseModel):
    """Call id and enum names only: no eid (hex that can read as a card number), no staff user id (offered_to, owner)."""
    id: Id
    at: Stamp = None
    qid: Name = None
    state: Name = None
    priority: Name = None
    trigger: Name = None


class FlowPublished(BaseModel):
    flow: Name = None
    version: Name = None
    sha256: Sha


class LineBound(BaseModel):
    line: Name = None
    flow: Name = None
    version: Name = None


MODELS = [CallList, CallDetail, CallActions, CallRefusals, CallTurns, StepEvent, TranscriptEvent, TranscriptCutEvent, EndedEvent, EscalationEvent, FlowPublished, LineBound,
          PartialEvent, SpeakingEvent, LiveSnapshot]
masking.check_models(MODELS)  # at import: a free-text field nobody marked stops the gateway from starting


class _Models:
    CallBase, StepEvent, TranscriptEvent, TranscriptCutEvent, EndedEvent, EscalationEvent = CallBase, StepEvent, TranscriptEvent, TranscriptCutEvent, EndedEvent, EscalationEvent
    PartialEvent, SpeakingEvent = PartialEvent, SpeakingEvent
    SEQ_MAX = SEQ_MAX


def make_hub(calls: CallsConfig) -> events.EventHub:
    return events.EventHub(calls.client, _Models, ring_size=calls.ring_size, queue_size=calls.queue_size,
                           max_streams=calls.max_streams, max_total=calls.max_total, poll_interval=calls.poll_interval, backoff_cap=calls.backoff_cap,
                           long_poll=calls.long_poll)


@contextmanager
def _trace(request: Request):
    """Continue the caller's trace for the upstream requests made inside."""
    tp = request.headers.get("traceparent")
    token = otel_context.attach(extract({"traceparent": tp})) if tp else None
    try:
        yield
    finally:
        if token is not None:
            otel_context.detach(token)


MESSAGES = {"missing": "Live calls are not configured on this server.",
            "rejected": "The gateway is not authorised to read live calls; check the staff token setting."}


def _down(request: Request, who: Subject, call_id: str | None, cause: str = "down", action: str = "calls.read",
          resource: str | None = None) -> ApiError:
    try:
        request.app.state.ctx.audit.write(who.user.staff_id, action, resource or request.url.path, "failure", call_id=call_id,
                                          reason="upstream_down")
    except Exception as e:
        log.error(json.dumps({"event": "audit_unavailable", "error_type": type(e).__name__}))
        return ApiError(503, "audit_unavailable", "The request cannot be recorded right now.")
    if cause in MESSAGES:
        return ApiError(503, "not_configured", MESSAGES[cause])
    return ApiError(503, "dependency_down", "Live call data is not available right now.")


def _cause(e: Exception) -> str:
    return e.reason if isinstance(e, NotConfigured) else "down"


def _can(user) -> list[str]:
    return [a for a in ("calls.watch",) if authorize(user, a).allowed]


def trace_link(user, trace_id: str | None, base: str | None = None) -> str | None:
    base = (os.environ.get("CONSOLE_TRACE_URL", "") if base is None else base).rstrip("/")
    ok = trace_id and re.fullmatch(r"https?://[^\s?#]+", base) and authorize(user, "calls.watch").allowed
    return f"{base}/project/synapse/traces/{trace_id}" if ok else None


def _sse(ev: events.Event) -> str:
    head = f"id: {ev.id}\n" if ev.id is not None else ""
    return f"{head}event: {ev.kind}\ndata: {json.dumps(masking.mask_value(ev.data))}\n\n"


def _last_id(request: Request) -> tuple[int | None, bool]:
    raw = request.headers.get("last-event-id") or request.query_params.get("last_event_id")
    if not raw:
        return None, False
    return (int(raw), False) if raw.isascii() and raw.isdigit() and len(raw) < 18 else (None, True)


def _acts(names, outcomes, model):
    """The shape of an acts read (actions, refusals): a row call-state sends that this console does not know is dropped, not a 503."""
    def shape(call_id: str, row: dict) -> dict:
        items = [i for i in row["items"] if isinstance(i, dict) and i.get("action") in names and i.get("outcome") in outcomes]
        return model.model_validate({"call_id": call_id, "items": items, "truncated": row["truncated"] is True}).model_dump()
    return shape


def _turns(call_id: str, row: dict) -> dict:
    """The timings from the call's detail; a call-state from before turns were kept has none: an empty list."""
    return CallTurns.model_validate({"call_id": call_id, "items": row.get("turns") or []}).model_dump()


def _context_events(tools: ToolsConfig, call_id: str) -> list[dict]:
    """The call's context compactions from the worker's audit rows (files and verified chain), oldest first: time and
    kind only. Blocking: run off the event loop. An unreadable chain shows none, and says so in the log.
"""
    rows = list(tail_rows(tools.audit_files))
    try:
        if tools.audit_chain:
            rows += [r for _, r in _chain_iter(*tools.audit_chain)]
    except ApiError as e:
        log.warning(json.dumps({"event": "turns_context_unreadable", "code": e.code}))
    got = [{"at": r.get("ts"), "kind": CONTEXT_KINDS[r["reason"]]} for r in rows
           if r.get("action") == CONTEXT_ACTION and r.get("call_id") == call_id and isinstance(r.get("reason"), str) and r["reason"] in CONTEXT_KINDS]
    return [ContextEvent.model_validate(e).model_dump() for e in sorted(got, key=lambda e: str(e["at"]))[-CONTEXT_MAX:]]


OPEN_EVERY = 30.0  # seconds: a call's last open is written at most this often per console process


def _epoch(stamp) -> float | None:
    try:
        return datetime.fromisoformat(stamp).timestamp() if isinstance(stamp, str) else None
    except ValueError:
        return None


def attention(row: dict, live: bool, opened: float | None) -> list[str]:
    """Why a call needs a person to look: a flag nobody opened the call after, the caller angry on the newest judged line of a
    live call, a high risk on a live call or one nobody opened after it."""
    unseen = lambda at: opened is None or (_epoch(at) or 0) > opened  # noqa: E731
    risk = (row.get("worst") or {}).get("guard") or {}
    return [why for why, on in (("flag", row.get("flagged_at") is not None and unseen(row["flagged_at"])),
                                ("angry", live and (row.get("mood") or [None])[-1] in ("angry", "distressed")),
                                ("risk", risk.get("value") == "high" and (live or unseen(risk.get("at"))))) if on]


class Watcher:
    """calls.watch reads of one call from call-state, shared by every router that serves one (this module, explain_api), so
    a call's first view in a console session writes one audit row whichever panel asked first. Each view also stamps the
    call's last open (console db), which clears the wall's "nobody opened it" attention."""

    def __init__(self, calls: CallsConfig, hub: events.EventHub, db: Path | None = None):
        self.client, self.hub, self.db = calls.client, hub, db
        self.opened: OrderedDict[str, float] = OrderedDict()
        self.seen: OrderedDict[tuple[str, str], None] = OrderedDict()
        self.writing: dict[tuple[str, str, str], asyncio.Future] = {}
        self.trail_reads = RateLimit(time.time, limit=20)

    async def trail_read(self, request: Request, who: Subject, call_id: str) -> None:
        """The reads that verify the worker's whole audit chain (turns, explain): 20 a minute per session and call, so reopening a panel
        in a loop cannot load the console without bound; a second call's panel has its own count. The chain is still verified on every read that is allowed."""
        if not self.trail_reads.allow(f"{who.sid}:{call_id}"):
            await audit_off(request.app.state.ctx, who.user.staff_id, "calls.watch", request.url.path, "denied", "rate_limit", call_id=call_id)
            raise ApiError(429, "rate_limited", "Too many requests. Try again in a minute.", headers={"Retry-After": "60"})

    async def read(self, call_id: str, request: Request, who: Subject, fetch, shape: Callable[[str, dict], dict]) -> dict:
        """`fetch(call_id)` from call-state, cut by `shape` to its response model. One audit row for the first view of a
        call in a console session; the page's later polls are not audited again."""
        hub, client, seen = self.hub, self.client, self.seen
        if not CALL_ID.fullmatch(call_id):
            raise ApiError(404, "not_found", "Nothing was found here.")
        if hub.cause or client is None:
            raise await asyncio.to_thread(_down, request, who, call_id, hub.cause or "missing", action="calls.watch")
        try:
            with _trace(request):
                row = await fetch(call_id)
            if row is None:
                raise ApiError(404, "not_found", "Nothing was found here.")
            out = shape(call_id, row)
        except (CallStateDown, ValidationError, TypeError, KeyError) as e:
            log.warning(json.dumps({"event": "calls_upstream_failed", "call_id": call_id, "error_type": type(e).__name__}))
            raise await asyncio.to_thread(_down, request, who, call_id, _cause(e), action="calls.watch") from None
        await self.note(request, who, call_id)
        await asyncio.to_thread(self._open, call_id)
        return out

    def _open(self, call_id: str) -> None:
        """Blocking. A failed write is logged, never fails the read: the wall shows the call as not opened yet."""
        now = time.time()
        if self.db is None or now - self.opened.get(call_id, 0.0) < OPEN_EVERY:
            return
        try:
            with tx(self.db) as c:
                c.execute("INSERT INTO call_opens(call_id, at) VALUES(?, ?) ON CONFLICT(call_id) DO UPDATE SET at=excluded.at", (call_id, now))
        except Exception as e:
            log.warning(json.dumps({"event": "call_open_unwritten", "error_type": type(e).__name__}))
            return
        self.opened[call_id] = now
        self.opened.move_to_end(call_id)
        if len(self.opened) > SEEN_MAX:
            self.opened.popitem(last=False)

    def opens(self, ids: list[str]) -> dict[str, float]:
        """Blocking: call id -> when anyone last opened it. Unreadable: none, so every flag still shows."""
        if self.db is None or not ids:
            return {}
        try:
            with tx(self.db) as c:
                return dict(c.execute(f"SELECT call_id, at FROM call_opens WHERE call_id IN ({','.join('?' * len(ids))})", ids).fetchall())
        except Exception as e:
            log.warning(json.dumps({"event": "call_opens_unreadable", "error_type": type(e).__name__}))
            return {}

    async def note(self, request: Request, who: Subject, call_id: str, action: str = "calls.watch", reason: str = "ok") -> None:
        """One audit row for the first view of a call in a console session, per action; later views are not audited again.
        A failed write raises (a 503): the caller sends nothing."""
        seen = self.seen
        key = (hashlib.sha256(who.sid.encode()).hexdigest(), call_id, action)  # the session's hash, as the session store keeps it; never in the row
        if key in seen:
            seen.move_to_end(key)
            return
        if (w := self.writing.get(key)) is None:
            w = self.writing[key] = asyncio.ensure_future(self._first(request, who, call_id, action, reason, key))
        await asyncio.shield(w)

    async def _first(self, request, who, call_id, action, reason, key) -> None:
        try:
            await audit_off(request.app.state.ctx, who.user.staff_id, action, request.url.path, "success", reason, call_id=call_id)
            self.seen[key] = None  # only after the write: a failed write leaves the next view to be audited
            if len(self.seen) > SEEN_MAX:
                self.seen.popitem(last=False)
        finally:
            self.writing.pop(key, None)


def build_router(calls: CallsConfig, hub: events.EventHub, watcher: Watcher, tools: ToolsConfig | None = None) -> APIRouter:
    tools = tools or ToolsConfig()
    r = APIRouter(prefix="/api")
    client = calls.client
    _watched = watcher.read

    @r.get("/calls", response_model=CallList)
    async def list_calls(request: Request, state: Literal["live", "ended", "all"] = "live",
                         who: Subject = Depends(require("calls.read"))):
        if not authorize(who.user, "calls.read", {}).allowed:
            return {"items": [], "next": None}
        if hub.cause or client is None:
            raise await asyncio.to_thread(_down, request, who, None, hub.cause or "missing")
        try:
            watch = authorize(who.user, "calls.watch").allowed  # the row holds what the story page shows: its own permission
            with _trace(request):
                rows = await client.list_calls(state, 50, overview=watch)
            opened = await asyncio.to_thread(watcher.opens, [r["id"] for r in rows if isinstance(r.get("id"), str)]) if watch else {}
            can = _can(who.user)

            def wall(row):
                ov = row.get("overview")
                return {**ov, "attention": attention(ov, row.get("state") == "live", opened.get(row.get("id")))} if watch and isinstance(ov, dict) else None

            items = []
            for row in rows:  # one row the wall cannot read is dropped, never the whole wall
                try:
                    items.append(CallListItem.model_validate({**row, "can": can, "overview": wall(row)}, context={"call_id": row.get("id")}))
                except (ValidationError, TypeError, AttributeError) as e:
                    log.warning(json.dumps({"event": "calls_row_dropped", "error_type": type(e).__name__}))
            if rows and not items:
                raise TypeError("no readable row")  # every row bad is a broken feed, not one odd row: the usual 503
            return CallList(items=items).model_dump()
        except (CallStateDown, ValidationError, TypeError) as e:
            log.warning(json.dumps({"event": "calls_upstream_failed", "error_type": type(e).__name__}))
            raise await asyncio.to_thread(_down, request, who, None, _cause(e)) from None

    @r.get("/calls/{call_id}", response_model=CallDetail)
    async def get_call(call_id: str, request: Request, who: Subject = Depends(require("calls.read"))):
        if not CALL_ID.fullmatch(call_id) or not authorize(who.user, "calls.read", {"owner_id": who.user.id}).allowed:
            raise ApiError(404, "not_found", "Nothing was found here.")  # own-only roles pass here; the real owner is checked below
        if hub.cause or client is None:
            raise await asyncio.to_thread(_down, request, who, call_id, hub.cause or "missing")
        try:
            with _trace(request):
                row = await client.get_call(call_id)
            if row is None:
                raise ApiError(404, "not_found", "Nothing was found here.")
            owner_id = who.user.id if row.get("owner") == who.user.staff_id else None
            if not authorize(who.user, "calls.read", {"owner_id": owner_id}).allowed:
                raise ApiError(404, "not_found", "Nothing was found here.")  # not yours, or no owner: same answer as no such call
            out = CallDetail.model_validate({**row, "can": _can(who.user), "trace_ref": None,
                                             "transcript": [{**t, "flag": None} for t in row.get("transcript", [])]},
                                            context={"call_id": call_id})
            out.trace_ref = f"trace:{out.trace_id}" if out.trace_id else None
            out.trace_url = trace_link(who.user, out.trace_id)
            out = out.model_dump()
        except (CallStateDown, ValidationError, TypeError, AttributeError) as e:
            log.warning(json.dumps({"event": "calls_upstream_failed", "call_id": call_id, "error_type": type(e).__name__}))
            raise await asyncio.to_thread(_down, request, who, call_id, _cause(e)) from None
        out["transcript"] = await asyncio.to_thread(name_persons, request.app.state.ctx, who.user, out["transcript"])
        log.info(json.dumps({"event": "call_detail", "call_id": call_id}))
        return out

    @r.get("/calls/{call_id}/actions", response_model=CallActions)
    async def call_actions(call_id: str, request: Request, who: Subject = Depends(require("calls.watch"))):
        return await _watched(call_id, request, who, client and client.call_actions, _acts(ACTIONS, ("done", "refused"), CallActions))

    @r.get("/calls/{call_id}/refusals", response_model=CallRefusals)
    async def call_refusals(call_id: str, request: Request, who: Subject = Depends(require("calls.watch"))):
        """Refused verification and hand-off attempts on one call, oldest first: time, act and outcome only."""
        return await _watched(call_id, request, who, client and client.call_refusals, _acts(REFUSAL_ACTIONS, ("refused",), CallRefusals))

    @r.get("/calls/{call_id}/turns", response_model=CallTurns)
    async def call_turns(call_id: str, request: Request, who: Subject = Depends(require("calls.watch"))):
        """Per-turn timings of one call, oldest first: speech-to-text, model first token, speech first byte, first audio,
        input tokens; and when the worker compacted an agent's context (`context`)."""
        await watcher.trail_read(request, who, call_id)
        out = await _watched(call_id, request, who, client and client.get_call, _turns)
        return {**out, "context": await asyncio.to_thread(_context_events, tools, call_id)}

    def may_follow(user, row: dict) -> bool:
        """Deny by default: a supervisor follows any call; an agent only one offered to them or held by them now."""
        return authorize(user, "calls.watch").allowed or (authorize(user, "calls.read", {"owner_id": user.id}).allowed
                                                            and user.staff_id in (row.get("live_readers") or []))

    async def fetch(request: Request, who: Subject, call_id: str) -> dict | None:
        try:
            with _trace(request):
                return await client.get_call(call_id)
        except CallStateDown as e:
            log.warning(json.dumps({"event": "calls_upstream_failed", "call_id": call_id, "error_type": type(e).__name__}))
            raise await asyncio.to_thread(_down, request, who, call_id, _cause(e)) from None

    def snapshot(row: dict) -> dict:
        speaking = row.get("speaking") if isinstance(row.get("speaking"), dict) else {}
        return LiveSnapshot.model_validate({
            "transcript": [{**t, "flag": None} for t in row.get("transcript") or []],
            "partials": row.get("partials") or [],
            "speaking": {k: v for k, v in speaking.items() if k in ("caller", "agent", "person") and type(v) is bool}},
            context={"call_id": row.get("id")}).model_dump()

    @r.get("/calls/{call_id}/live", response_class=Response, responses={200: {"description": "Server-sent events", "content": {
        "text/event-stream": {"schema": {"type": "string"}}}}})
    async def live(call_id: str, request: Request, who: Subject = Depends(require("calls.read"))):
        """One followed call's live transcript: a snapshot, then this call's finals, cuts, partials, who is speaking and
        its end. Partials never go on /events. Every stream is checked again on every escalation of the call and every
        LIVE_RECHECK seconds (the user's roles now, and for an agent the offer or hold now), and ends with `revoked`."""
        ctx = request.app.state.ctx
        watch = authorize(who.user, "calls.watch").allowed
        if not CALL_ID.fullmatch(call_id) or not (watch or authorize(who.user, "calls.read", {"owner_id": who.user.id}).allowed):
            raise ApiError(404, "not_found", "Nothing was found here.")
        if hub.cause or client is None:
            raise await asyncio.to_thread(_down, request, who, call_id, hub.cause or "missing")
        lease = hub.lease(who.sid, live=True)
        sub, _, _ = hub.subscribe(None)  # before the read: nothing between the snapshot and the stream is missed
        sub.call_id = call_id
        try:
            row = await fetch(request, who, call_id)
            if row is None or not may_follow(who.user, row):
                raise ApiError(404, "not_found", "Nothing was found here.")  # not yours: the same answer as no such call
            try:
                first = snapshot(row)
            except (ValidationError, TypeError, AttributeError) as e:
                log.warning(json.dumps({"event": "calls_upstream_failed", "call_id": call_id, "error_type": type(e).__name__}))
                raise await asyncio.to_thread(_down, request, who, call_id) from None
            await watcher.note(request, who, call_id, "calls.watch" if watch else "calls.read", "ok" if watch else "live_view")
        except BaseException:
            hub.unsubscribe(sub)
            lease.release()
            raise

        async def still_allowed() -> bool | None:
            """For every viewer: the user as stored now (roles can change) and the call as call-state has it now. True or
            False; None when call-state cannot say. Never allowed by default: the caller ends the stream."""
            user = await asyncio.to_thread(ctx.users.get, who.user.id)
            if user is None:
                return False
            try:
                r = await client.get_call(call_id)
            except Exception as e:
                log.warning("call %s: follow check: call-state did not answer: %s", call_id, type(e).__name__)
                return None
            return r is not None and may_follow(user, r)

        async def gen():
            try:
                yield "retry: 2000\n\n"
                yield _sse(events.Event(None, "snapshot", first))
                pinged = checked = time.monotonic()
                while await asyncio.to_thread(signed_in, ctx, who):
                    sub.wake.clear()
                    drained = sub.drain()
                    mine = [ev for ev in drained if ev.kind == "reset" or ev.data.get("id") == call_id]
                    # access is rechecked before every batch: on an escalation of the call and every LIVE_RECHECK seconds
                    if any(ev.kind == "escalation" for ev in mine) or time.monotonic() - checked >= LIVE_RECHECK:
                        checked = time.monotonic()
                        allowed = await still_allowed()
                        if allowed is None:  # call-state cannot say: end it, the reconnect goes through the checks again
                            yield _sse(events.Event(None, "reset", {}))
                            return
                        if not allowed:
                            yield _sse(events.Event(None, "revoked", {}))
                            return
                    for ev in mine:
                        if ev.kind == "reset":
                            yield _sse(ev)
                            return
                        if ev.kind in LIVE_FRAMES:
                            yield _sse(ev)
                            if ev.kind == "call.ended":
                                return
                    if sub.closed:
                        return
                    if time.monotonic() - pinged >= calls.ping_interval:
                        pinged = time.monotonic()
                        yield ": ping\n\n"
                    try:
                        await asyncio.wait_for(sub.wake.wait(), calls.tick)
                    except asyncio.TimeoutError:
                        pass
            finally:
                hub.unsubscribe(sub)
                lease.release()

        def end() -> None:
            hub.unsubscribe(sub)
            lease.release()

        return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
                                 background=BackgroundTask(end))

    @r.get("/events", response_class=Response, responses={200: {"description": "Server-sent events", "content": {
        "text/event-stream": {"schema": {"type": "string"}}}}})
    async def stream(request: Request, who: Subject = Depends(require("calls.read"))):
        ctx = request.app.state.ctx
        last, invalid = _last_id(request)
        lease = hub.lease(who.sid)

        async def gen():
            sub = None
            try:
                sub, replay, reset = hub.subscribe(last, invalid)
                if len(replay) <= calls.queue_size:
                    sub.frames[:0] = replay
                yield "retry: 2000\n\n"
                if reset:
                    yield _sse(events.Event(None, "reset", {}))
                if len(replay) > calls.queue_size:
                    yield _sse(events.Event(None, "reset", {}))
                    return
                pinged = time.monotonic()
                while await asyncio.to_thread(signed_in, ctx, who):
                    sub.wake.clear()
                    for ev in sub.drain():
                        if events.visible(who.user, ev.kind, ev.data):
                            yield _sse(ev.__class__(ev.id, ev.kind, {**ev.data, "can": _can(who.user)} if ev.kind == "call.started" else ev.data))
                    if sub.closed:
                        return
                    if time.monotonic() - pinged >= calls.ping_interval:
                        pinged = time.monotonic()
                        yield ": ping\n\n"
                        if hub.cause:
                            yield ": not configured\n\n" if hub.cause in MESSAGES else ": upstream unavailable\n\n"
                    try:
                        await asyncio.wait_for(sub.wake.wait(), calls.tick)
                    except asyncio.TimeoutError:
                        pass
            finally:
                if sub is not None:
                    hub.unsubscribe(sub)
                lease.release()

        return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
                                 background=BackgroundTask(lease.release))

    return r
