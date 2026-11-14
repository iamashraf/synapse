"""Live calls: GET /api/calls, GET /api/calls/{id} and the SSE stream GET /api/events.

Every string that leaves is masked twice (the response models, then the hub or the route). Call-state being down is
503 `dependency_down` with one audit row, never a cached or allowed answer. The call id is checked as 32 hex before
any upstream request.
"""
import asyncio
import json
import logging
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response, StreamingResponse
from opentelemetry import context as otel_context
from opentelemetry.propagate import extract
from pydantic import BaseModel, Field, ValidationError, ValidationInfo, field_validator

from . import events, masking
from .auth import Subject, require
from .authz import authorize
from .callstate_client import CallState, CallStateDown, NotConfigured
from .errors import ApiError
from .masking import Masked, Safe

log = logging.getLogger("synapse.console")
CALL_ID = re.compile(r"[0-9a-f]{32}")
Id = Annotated[Safe, Field(pattern=r"^[0-9a-f]{32}$")]


@dataclass
class CallsConfig:
    client: CallState | None
    poll_interval: float = 1.0
    ping_interval: float = 15.0
    tick: float = 0.5  # how often a stream rechecks its session
    ring_size: int = 1000
    queue_size: int = 256
    max_streams: int = 3
    backoff_cap: float = 10.0


class CallBase(BaseModel):
    id: Id
    line: Masked | None = None
    flow: Masked | None = None
    version: Masked | None = None
    step: Masked | None = None
    step_type: Masked | None = None
    agent: Masked | None = None
    tier: Masked | None = None
    state: Literal["live", "ended"]
    started_at: Safe | None = None
    step_entered_at: Safe | None = None
    trace_id: Annotated[Safe, Field(pattern=r"^[0-9a-f]{32}$")] | None = None


    @field_validator("trace_id", mode="before")
    @classmethod
    def _bad_trace_id_is_null(cls, v, info: ValidationInfo):
        if v is None or (isinstance(v, str) and CALL_ID.fullmatch(v)):
            return v
        log.warning(json.dumps({"event": "bad_trace_id", "call_id": info.data.get("id")}))
        return None


class CallItem(CallBase):
    can: list[Safe]


class TranscriptItem(BaseModel):
    at: Safe
    who: Literal["caller", "agent", "system"]
    text: Masked
    flag: None = None


class PathItem(BaseModel):
    step: Masked
    event: Masked
    at: Safe


class GraphRef(BaseModel):
    flow: Masked
    version: Masked


class CallDetail(CallItem):
    trace_ref: Safe | None = None
    transcript: list[TranscriptItem]
    path: list[PathItem]
    graph_ref: GraphRef | None = None
    ended_reason: Masked | None = None


class CallList(BaseModel):
    items: list[CallItem]
    next: Safe | None = None


class StepEvent(BaseModel):
    id: Id
    step: Masked
    event: Masked
    at: Safe


class TranscriptEvent(BaseModel):
    id: Id
    at: Safe
    who: Literal["caller", "agent", "system"]
    text: Masked
    flag: None = None


class EndedEvent(BaseModel):
    id: Id
    at: Safe
    reason: Masked


class FlowPublished(BaseModel):
    flow: Masked
    version: Masked
    sha256: Safe


class LineBound(BaseModel):
    line: Masked
    flow: Masked
    version: Masked


MODELS = [CallList, CallDetail, StepEvent, TranscriptEvent, EndedEvent, FlowPublished, LineBound]
masking.check_models(MODELS)  # at import: a free-text field nobody marked stops the gateway from starting


class _Models:
    CallBase, StepEvent, TranscriptEvent, EndedEvent = CallBase, StepEvent, TranscriptEvent, EndedEvent


def make_hub(calls: CallsConfig) -> events.EventHub:
    return events.EventHub(calls.client, _Models, ring_size=calls.ring_size, queue_size=calls.queue_size,
                           max_streams=calls.max_streams, poll_interval=calls.poll_interval, backoff_cap=calls.backoff_cap)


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


def _down(request: Request, who: Subject, call_id: str | None, cause: str = "down") -> ApiError:
    try:
        request.app.state.ctx.audit.write(who.user.id, "calls.read", request.url.path, "failure", call_id=call_id,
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


def _sse(ev: events.Event) -> str:
    head = f"id: {ev.id}\n" if ev.id is not None else ""
    return f"{head}event: {ev.kind}\ndata: {json.dumps(masking.mask_value(ev.data))}\n\n"


def _last_id(request: Request) -> tuple[int | None, bool]:
    raw = request.headers.get("last-event-id") or request.query_params.get("last_event_id")
    if not raw:
        return None, False
    return (int(raw), False) if raw.isascii() and raw.isdigit() and len(raw) < 18 else (None, True)


def build_router(calls: CallsConfig, hub: events.EventHub) -> APIRouter:
    r = APIRouter(prefix="/api")
    client = calls.client

    @r.get("/calls", response_model=CallList)
    async def list_calls(request: Request, state: Literal["live", "ended", "all"] = "live",
                         who: Subject = Depends(require("calls.read"))):
        if not authorize(who.user, "calls.read", {}).allowed:
            return {"items": [], "next": None}  # call-state carries no owner, so an agent owns nothing
        if hub.cause or client is None:
            raise _down(request, who, None, hub.cause or "missing")
        try:
            with _trace(request):
                rows = await client.list_calls(state, 50)
            can = _can(who.user)
            return CallList(items=[CallItem(**{**row, "can": can}) for row in rows]).model_dump()
        except (CallStateDown, ValidationError, TypeError) as e:
            log.warning(json.dumps({"event": "calls_upstream_failed", "error_type": type(e).__name__}))
            raise _down(request, who, None, _cause(e)) from None

    @r.get("/calls/{call_id}", response_model=CallDetail)
    async def get_call(call_id: str, request: Request, who: Subject = Depends(require("calls.read"))):
        if not CALL_ID.fullmatch(call_id) or not authorize(who.user, "calls.read", {}).allowed:
            raise ApiError(404, "not_found", "Nothing was found here.")
        if hub.cause or client is None:
            raise _down(request, who, call_id, hub.cause or "missing")
        try:
            with _trace(request):
                row = await client.get_call(call_id)
            if row is None:
                raise ApiError(404, "not_found", "Nothing was found here.")
            out = CallDetail(**{**row, "can": _can(who.user), "trace_ref": None,
                                "transcript": [{**t, "flag": None} for t in row.get("transcript", [])]})
            out.trace_ref = f"trace:{out.trace_id}" if out.trace_id else None  # only from the validated id, never invented
            out = out.model_dump()
        except (CallStateDown, ValidationError, TypeError, AttributeError) as e:
            log.warning(json.dumps({"event": "calls_upstream_failed", "call_id": call_id, "error_type": type(e).__name__}))
            raise _down(request, who, call_id, _cause(e)) from None
        log.info(json.dumps({"event": "call_detail", "call_id": call_id}))
        return out

    @r.get("/events", response_class=Response, responses={200: {"description": "Server-sent events", "content": {
        "text/event-stream": {"schema": {"type": "string"}}}}})
    async def stream(request: Request, who: Subject = Depends(require("calls.read"))):
        ctx = request.app.state.ctx
        last, invalid = _last_id(request)
        hub.acquire(who.sid)

        async def gen():
            sub = None
            try:
                sub, replay, reset = hub.subscribe(last, invalid)
                yield "retry: 2000\n\n"
                if reset:
                    yield _sse(events.Event(None, "reset", {}))
                if len(replay) > calls.queue_size:
                    yield _sse(events.Event(None, "reset", {}))
                    return
                for ev in replay:
                    sub.frames.append(ev)
                pinged = time.monotonic()
                while ctx.sessions.peek(who.sid) and ctx.users.get(who.user.id):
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
                hub.release(who.sid)

        return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    return r
