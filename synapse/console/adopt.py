"""The real adopter: a bind is accepted only when call-state, after re-reading flows/, reports it adopted.

Adopted means `verified` is true and some line entry equals the bound flow, version and sha256. (The seam passes no
line id, so another line already on that exact version would also match; the bind just wrote this line's pin first.)
Any failure to ask is an exception, so the route answers 503: never an allow.

Also GET /api/lines/shadowed: the studio lines call-state says flows/ takes the callers of. Not knowing is a 503, never an empty list.
"""
import asyncio
import concurrent.futures
import json
import logging
import re
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ValidationError

from .auth import Subject, require
from .callstate_client import CallState, CallStateDown, NotConfigured
from .calls_api import CallsConfig, _cause, _down, _trace
from .flows_api import AdoptResult, FlowsConfig, _registry
from .masking import check_models, safe

log = logging.getLogger("synapse.console")
ADOPT_WAIT = 10  # seconds the bind waits for call-state to re-read flows/
LineId = safe(r"[A-Za-z0-9_-]{1,64}")


class ShadowedLine(BaseModel):
    line: LineId
    reason: Literal["line_id", "number"]
    reaches: LineId


class ShadowedLines(BaseModel):
    items: list[ShadowedLine]


check_models([ShadowedLines])


def _shadowed(line: str, why: str) -> dict:
    """call-state's "line_id" or "number (<flows line>)"; anything else is left for the model to refuse."""
    if why == "line_id":
        return {"line": line, "reason": why, "reaches": line}
    number = re.fullmatch(r"number \((.+)\)", why)
    return {"line": line, "reason": "number" if number else why, "reaches": number[1] if number else line}


def build_router(calls: CallsConfig) -> APIRouter:
    r = APIRouter(prefix="/api")

    @r.get("/lines/shadowed", response_model=ShadowedLines)
    async def shadowed(request: Request, who: Subject = Depends(require("lines.read"))):
        hub, client = request.app.state.hub, calls.client
        if hub.cause or client is None:
            raise await asyncio.to_thread(_down, request, who, None, hub.cause or "missing", "lines.read")
        try:
            with _trace(request):
                raw = await client.adopted()
            return ShadowedLines(items=[_shadowed(k, v) for k, v in sorted(raw["studio_shadowed"].items())])
        except (CallStateDown, ValidationError, TypeError, KeyError, AttributeError) as e:
            log.warning(json.dumps({"event": "shadowed_upstream_failed", "error_type": type(e).__name__}))
            raise await asyncio.to_thread(_down, request, who, None, _cause(e), "lines.read") from None

    return r


def make_adopter(client: CallState, hub, cfg: FlowsConfig):
    def run(coro):
        loop = hub.loop
        if loop is not None and loop.is_running():  # the client belongs to the server's loop
            fut = asyncio.run_coroutine_threadsafe(coro, loop)
            try:
                return fut.result(timeout=ADOPT_WAIT)
            except concurrent.futures.TimeoutError:
                fut.cancel()  # a late reload must not keep running on the server's loop
                raise
        return asyncio.run(coro)

    def adopt(flow: str, version: str) -> AdoptResult:
        if not getattr(client, "configured", True):
            raise NotConfigured("missing")
        entry = _registry(cfg).flows.get(flow)
        v = entry.versions.get(version) if entry else None
        if v is None:
            return AdoptResult(False, "unknown_version")
        r = run(client.reload_flows())
        if not isinstance(r, dict) or not isinstance(r.get("lines"), dict):
            raise CallStateDown("shape")
        ok = r.get("verified") is True and any(
            isinstance(l, dict) and (l.get("flow"), l.get("version"), l.get("sha256")) == (flow, version, v.sha256)
            for l in r["lines"].values())
        return AdoptResult(ok, "" if ok else "not_adopted")
    return adopt
