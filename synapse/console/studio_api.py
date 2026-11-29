"""/api/studio/chat/*: the builder assistant's staff routes, proxied to the studio service. Admin only (studio.chat).

The studio reads who the staff member is from X-Synapse-Staff, which this gateway builds from the verified session (user name and
highest role) and which the studio trusts only from the mTLS peer `staff-gateway`. Nothing the browser sent, in a header or in the body,
reaches that header. Every call writes an attempt row before the studio is asked (an audit outage blocks it) and an outcome row after.
Responses are masked with the one masker; opaque ids pass untouched."""
import json
import logging
import re
from typing import Any

import httpx
from fastapi import APIRouter, Depends, Request, Response

from synapse.studio.blocks.common import NAME
from synapse.studio.store import KINDS
from . import masking
from .auth import Subject, audit, require
from .authz import highest
from .errors import ApiError

log = logging.getLogger("synapse.console")
ACTION = "studio.chat"
BASE = "/internal/studio/v1/assistant/sessions"
DRAFTS = "/internal/studio/v1/drafts"
SID = re.compile(r"s[0-9a-f]{16}")
PID = re.compile(r"p[0-9a-f]{16}")
OPAQUE = re.compile(r"[a-z][0-9a-f]{16}")  # the studio's session, proposal and request ids
TIMEOUT = httpx.Timeout(10.0, connect=2.0)
PASS = {400: "bad_request", 403: "forbidden", 404: "not_found", 409: "conflict", 412: "conflict", 422: "invalid_request", 429: "rate_limited"}


def mask(v: Any) -> Any:
    if isinstance(v, str):
        return v if OPAQUE.fullmatch(v) else masking.mask_text(v)
    if isinstance(v, dict):
        return {k: mask(x) for k, x in v.items()}
    if isinstance(v, list):
        return [mask(x) for x in v]
    return v


def build_router(client: httpx.AsyncClient | None) -> APIRouter:
    """`client` is built for the studio's base URL with mutual TLS under the identity staff-gateway; None answers 503."""
    r = APIRouter(prefix="/api/studio/chat")
    d = APIRouter(prefix="/api/studio/drafts")

    async def proxy(request: Request, who: Subject, method: str, path: str, audited: str, raw: bytes | None = None) -> Response:
        ctx = request.app.state.ctx
        audit(ctx, who.user.id, audited, request.url.path, "attempt", "ok")
        if client is None:
            raise ApiError(503, "not_configured", "The builder assistant is not configured on this server.")
        headers = {"X-Synapse-Staff": f"{who.user.name};{highest(who.user.all_roles)};", "Content-Type": "application/json"}
        try:
            res = await client.request(method, path, content=raw, headers=headers, params=dict(request.query_params))
        except httpx.HTTPError:
            raise ApiError(503, "dependency_down", "The builder assistant is not available right now.") from None
        outcome = "ok" if res.status_code < 400 else "denied" if res.status_code in (401, 403) else "error"
        try:
            ctx.audit.write(who.user.id, audited, request.url.path, outcome, reason=str(res.status_code))
        except Exception as e:  # best effort: the studio has already acted
            log.error(json.dumps({"event": "audit_unavailable", "error_type": type(e).__name__}))
        if res.status_code >= 400:
            code = PASS.get(res.status_code)
            if code is None:
                raise ApiError(503 if res.status_code == 503 else 502, "dependency_down", "The builder assistant refused or failed.")
            raise ApiError(res.status_code, code, "The builder assistant did not accept this request.")
        try:
            return Response(json.dumps(mask(res.json())), res.status_code, media_type="application/json")
        except ValueError:
            raise ApiError(502, "dependency_down", "The builder assistant answered in an unexpected form.") from None

    def sid(v: str) -> str:
        if not SID.fullmatch(v):
            raise ApiError(404, "not_found", "Nothing was found here.")
        return v

    def draft(kind: str, name: str) -> str:
        if kind not in KINDS or not NAME.fullmatch(name):
            raise ApiError(404, "not_found", "Nothing was found here.")
        return f"{DRAFTS}/{kind}/{name}"

    # review: the whole saved draft, then submit it as a candidate. Approval and activation are not served (spec: step-up)
    @d.get("/{kind}/{name}")
    async def draft_get(kind: str, name: str, request: Request, who: Subject = Depends(require(ACTION))):
        return await proxy(request, who, "GET", draft(kind, name), "studio.draft.read")

    @d.post("/{kind}/{name}/submit")
    async def draft_submit(kind: str, name: str, request: Request, who: Subject = Depends(require(ACTION))):
        return await proxy(request, who, "POST", draft(kind, name) + "/submit", "studio.draft.submit", await request.body())

    @r.post("/sessions")
    async def create(request: Request, who: Subject = Depends(require(ACTION))):
        return await proxy(request, who, "POST", BASE, "studio.chat.open")

    @r.post("/sessions/{s}/messages")
    async def post(s: str, request: Request, who: Subject = Depends(require(ACTION))):
        return await proxy(request, who, "POST", f"{BASE}/{sid(s)}/messages", "studio.chat.message", await request.body())

    @r.get("/sessions/{s}/messages")
    async def messages(s: str, request: Request, who: Subject = Depends(require(ACTION))):
        return await proxy(request, who, "GET", f"{BASE}/{sid(s)}/messages", "studio.chat.read")

    @r.get("/sessions/{s}/proposals")
    async def proposals(s: str, request: Request, who: Subject = Depends(require(ACTION))):
        return await proxy(request, who, "GET", f"{BASE}/{sid(s)}/proposals", "studio.chat.read")

    @r.post("/sessions/{s}/proposals/{p}/accept")
    async def accept(s: str, p: str, request: Request, who: Subject = Depends(require(ACTION))):
        if not PID.fullmatch(p):
            raise ApiError(404, "not_found", "Nothing was found here.")
        return await proxy(request, who, "POST", f"{BASE}/{sid(s)}/proposals/{p}/accept", "studio.chat.accept", await request.body())

    top = APIRouter()
    top.include_router(r)
    top.include_router(d)
    return top
