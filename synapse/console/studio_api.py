"""/api/studio/chat/*: the builder assistant's staff routes, proxied to the studio service. Admin only (studio.chat).

The studio reads who the staff member is from X-Synapse-Staff, which this gateway builds from the verified session (user name and
every role, highest first, as the studio names them) and which the studio trusts only from the mTLS peer `staff-gateway`. Nothing the browser sent, in a header or in the body,
reaches that header. Every call writes an attempt row before the studio is asked (an audit outage blocks it) and an outcome row after.
Responses are masked with the one masker; opaque ids pass untouched.

/api/studio/<tail> (build_lifecycle_router) mirrors the studio's lifecycle routes the same way, plus POST /api/studio/stepup:
a password re-check that pays for one exact request (stepup.py). Only that request carries the step-up time in
X-Synapse-Staff, which the studio policy needs for live changes and approvals. The chat and draft routes never carry one."""
import asyncio
import json
import logging
import re
import time
from typing import Any

import httpx
from fastapi import APIRouter, Depends, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

from synapse.versioned import VERSION
from synapse.flow.catalogue import Catalogue, Tool
from synapse.guard import mask_display
from synapse.flow.graphview import body_of, from_graph_view, graph_view
from synapse.flow.loader import FlowFormatError, load_text
from synapse.prompts.registry import PROMPTS_ROOT
from . import stepup as grants
from .auth import BAD_LOGIN, DEVICE_COOKIE, Subject, _guarded, _read_login, audit, audit_off, require
from .errors import ApiError
from .flows_api import catalogue as flow_palette, publish_check
from .throttle import RateLimit

log = logging.getLogger("synapse.console")
STUDIO_ROLE = {"flow_designer": "studio_designer"}  # the studio policy's id for the flow designer persona


def staff_roles(who: Subject) -> str:
    """Every persona the person holds, highest first, so the studio policy judges the union (the first is its primary)."""
    return ",".join(STUDIO_ROLE.get(r, r) for r in who.user.all_roles)
ACTION = "studio.chat"
BASE = "/internal/studio/v1/assistant/sessions"
DRAFTS = "/internal/studio/v1/drafts"
SID = re.compile(r"s[0-9a-f]{16}")
PID = re.compile(r"p[0-9a-f]{16}")
OPAQUE = re.compile(r"[a-z][0-9a-f]{16}")  # the studio's session, proposal and request ids
TIMEOUT = httpx.Timeout(10.0, connect=2.0)
PASS = {400: "bad_request", 403: "forbidden", 404: "not_found", 409: "conflict", 412: "conflict", 422: "invalid_request", 429: "rate_limited"}


def mask(v: Any) -> Any:
    if isinstance(v, str):  # staff-written definitions and the assistant's words, no caller data: a timeout stays readable
        return v if OPAQUE.fullmatch(v) else mask_display(v, durations=True)
    if isinstance(v, dict):
        return {k: mask(x) for k, x in v.items()}
    if isinstance(v, list):
        return [mask(x) for x in v]
    return v


def graph_of(body: Any) -> dict | None:
    """The canvas view of a flow body, or None when the body does not load as a flow (never an error: the caller shows the JSON)."""
    try:
        return graph_view(load_text(json.dumps(body), fmt="json"))
    except (FlowFormatError, ValueError, RecursionError):
        return None


def build_router(client: httpx.AsyncClient | None) -> APIRouter:
    """`client` is built for the studio's base URL with mutual TLS under the identity staff-gateway; None answers 503."""
    r = APIRouter(prefix="/api/studio/chat")
    d = APIRouter(prefix="/api/studio/drafts")

    async def proxy(request: Request, who: Subject, method: str, path: str, audited: str, raw: bytes | None = None, plain: bool = False) -> Response:
        ctx = request.app.state.ctx
        await audit_off(ctx, who.user.id, audited, request.url.path, "attempt", "ok")
        if client is None:
            raise ApiError(503, "not_configured", "The builder assistant is not configured on this server.")
        headers = {"X-Synapse-Staff": f"{who.user.name};{staff_roles(who)};", "Content-Type": "application/json"}
        try:
            res = await client.request(method, path, content=raw, headers=headers, params=dict(request.query_params))
        except httpx.HTTPError:
            raise ApiError(503, "dependency_down", "The builder assistant is not available right now.") from None
        outcome = "ok" if res.status_code < 400 else "denied" if res.status_code in (401, 403) else "error"
        try:
            await asyncio.to_thread(ctx.audit.write, who.user.id, audited, request.url.path, outcome, reason=str(res.status_code), role=",".join(who.user.all_roles))
        except Exception as e:  # best effort: the studio has already acted
            log.error(json.dumps({"event": "audit_unavailable", "error_type": type(e).__name__}))
        if res.status_code >= 400:
            code = PASS.get(res.status_code)
            if code is None:
                raise ApiError(503 if res.status_code == 503 else 502, "dependency_down", "The builder assistant refused or failed.")
            raise ApiError(res.status_code, code, "The builder assistant did not accept this request.")
        try:
            data = res.json()
            return Response(json.dumps(data if plain else mask(data)), res.status_code, media_type="application/json")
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
        if kind != "flow":
            return await proxy(request, who, "GET", draft(kind, name), "studio.draft.read")
        # a flow body holds ids, numbers and one staff-written description, no caller data: the graph the editor saves back is
        # built from it as stored (masking it would turn a hand Save into a rewrite); only the `body` shown stays masked
        res = await proxy(request, who, "GET", draft(kind, name), "studio.draft.read", plain=True)
        data = json.loads(res.body)
        return Response(json.dumps({**mask(data), "graph": graph_of(data.get("body"))}), res.status_code, media_type="application/json")

    @d.post("/{kind}/{name}/submit")
    async def draft_submit(kind: str, name: str, request: Request, who: Subject = Depends(require(ACTION))):
        return await proxy(request, who, "POST", draft(kind, name) + "/submit", "studio.draft.submit", await request.body())

    @r.post("/sessions")
    async def create(request: Request, who: Subject = Depends(require(ACTION))):
        return await proxy(request, who, "POST", BASE, "studio.chat.open")

    @r.delete("/sessions/{s}")  # the admin ends their own chat: it frees one of the three open slots
    async def close(s: str, request: Request, who: Subject = Depends(require(ACTION))):
        return await proxy(request, who, "DELETE", f"{BASE}/{sid(s)}", "studio.chat.close")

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


# -- the lifecycle (plan 2026-11-28): /api/studio/<tail> -> /internal/studio/v1/<tail>, one to one ---------------------------

LC_BASE = "/internal/studio/v1"
KINDS = ("tool", "guardrail", "policy", "template", "agent", "flow", "binding")  # = synapse.studio.store.KINDS (a test checks)
NAME = re.compile(r"[a-z][a-z_]{0,31}")  # = synapse.studio.blocks.common.NAME (a test checks)
DRAFT_CAP, BODY_CAP, STEPUP_CAP = 64 * 1024, 8 * 1024, 1024
SHA = re.compile(r"[0-9a-f]{64}")
ISO = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,6})?(Z|[+-]\d\d:\d\d)?")
# the request headers the studio reads, each pattern-checked; anything else the browser sent stays here
FORWARD = {"if-match": re.compile(r'"?([0-9]{1,9}|[0-9a-f]{64})"?'), "if-none-match": re.compile(r"\*"),
           "idempotency-key": re.compile(r"[0-9a-fA-F-]{36}")}
QUERY = {"from": re.compile(r"v[0-9]{3}|draft"), "to": re.compile(r"v[0-9]{3}|draft"), "version": VERSION,
         "limit": re.compile(r"[0-9]{1,3}"), "after": re.compile(r"[A-Za-z0-9_-]{1,200}")}
# keys whose values are shas, times and page cursors: they pass ONLY on a full match; staff-written subtrees never pass unmasked
SAFE = {"sha256": SHA, "version_sha": SHA, "report_sha": SHA, "catalogue_sha256": SHA, "floor_sha256": SHA,
        "packs_sha256": SHA, "created_at": ISO, "updated_at": ISO, "at": ISO, "next": QUERY["after"]}
STAFF_TEXT = ("body", "changes")  # the gate report is the studio's own facts: its shas pass by key like the rest
ETAG = re.compile(r'"[0-9]{1,9}"')
NOT_FOUND = "Nothing was found here."
STUDIO_ERRORS = {  # studio status -> (console status, code, fixed message)
    400: (400, "bad_request", "The studio did not accept this request."),
    403: (403, "forbidden", "You are not allowed to do this."),
    404: (404, "not_found", NOT_FOUND),
    409: (409, "conflict", "This cannot be done in the block's current state."),
    412: (412, "stale", "This changed since you loaded it. Reload and try again."),
    413: (413, "body_too_large", "The request body is too large."),
    415: (400, "bad_request", "The studio did not accept this request."),
    422: (422, "invalid_request", "The request has the wrong shape."),
    428: (428, "precondition_required", "Reload the page and try again."),
    429: (429, "rate_limited", "Too many requests. Try again later."),
}
ISSUES_MAX = 50
CHECK_CATALOGUE_TTL = 10.0  # seconds
CHECKS_PER_MINUTE = 240  # a debounced check runs about once a second while typing


def lc_mask(v: Any, key: str | None = None) -> Any:
    if isinstance(v, str):
        rx = SAFE.get(key)
        return v if rx is not None and rx.fullmatch(v) else mask(v)
    if isinstance(v, dict):
        return {k: mask(x) if k in STAFF_TEXT else lc_mask(x, k) for k, x in v.items()}
    if isinstance(v, list):
        return [lc_mask(x, key) for x in v]
    return v


def _short(v: Any, n: int = 80) -> str | None:
    return mask(v)[:n] if isinstance(v, str) else None


def studio_error(res: httpx.Response, challenge: str | None = None) -> ApiError:
    """The console error shape for a studio refusal: fixed text, the studio's facts (masked, capped) under details."""
    try:
        e = res.json().get("error")
    except (ValueError, AttributeError):
        e = None
    e = e if isinstance(e, dict) else {}
    status, scode = res.status_code, e.get("code")
    if status not in STUDIO_ERRORS:  # 401 (the gateway's identity was refused) and 5xx: the dependency failed
        return ApiError(503 if status == 503 else 502, "dependency_down", "The studio refused or failed.")
    out, code, message = STUDIO_ERRORS[status]
    details: dict = {"studio_code": scode if isinstance(scode, str) and re.fullmatch(r"[a-z_]{1,40}", scode) else None}
    for k in ("refusal", "reason", "rule_id"):
        if (x := _short(e.get(k))) is not None:
            details[k] = x
    rev = e.get("current_rev")
    if isinstance(rev, int) and not isinstance(rev, bool):
        details["current_rev"] = rev
    if isinstance(e.get("issues"), list) and e["issues"]:
        details["issues"] = [{f: _short(i.get(f)) for f in ("code", "path", "message")}
                             for i in e["issues"][:ISSUES_MAX] if isinstance(i, dict)]
    if status == 400 and scode == "validation_failed":
        code, message = "invalid", "The block has problems. Fix them and try again."
    if status == 403 and details.get("reason") == "step-up required":
        code, message = "step_up_required", "Enter your password again to do this."
        if challenge is not None:
            details["challenge"] = challenge  # the digest of the refused request: a step-up for it pays for it once
    return ApiError(out, code, message, details)


class StepUpBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    password: str = Field(max_length=256)
    challenge: str = Field(pattern=r"^[0-9a-f]{64}$")  # from the step_up_required answer it pays for


# (method, console path under /api/studio, console action, audited verb); the studio path is the same tail under LC_BASE
B = "/blocks/{kind}/{name}"
V = B + "/versions/{v}"
LIFECYCLE = (
    ("GET", "/blocks", "studio.read", "studio.read"),
    ("GET", B, "studio.read", "studio.read"),
    ("GET", B + "/draft", "studio.read", "studio.read"),
    ("PUT", B + "/draft", "studio.build", "studio.draft_save"),
    ("POST", B + "/draft/test", "studio.build", "studio.draft_test"),
    ("POST", B + "/publish", "studio.build", "studio.publish"),
    ("GET", B + "/versions", "studio.read", "studio.read"),
    ("GET", V, "studio.read", "studio.read"),
    ("GET", B + "/diff", "studio.read", "studio.read"),
    ("POST", V + "/gate", "studio.build", "studio.gate"),
    ("GET", V + "/gate", "studio.read", "studio.read"),
    ("POST", V + "/promote/test", "studio.build", "studio.promote_test"),
    ("POST", V + "/promote/live", "studio.promote", "studio.promote_live"),
    ("POST", V + "/approve", "studio.promote", "studio.approve"),
    ("POST", V + "/reject", "studio.disable", "studio.reject"),
    ("POST", B + "/rollback", "studio.promote", "studio.rollback"),
    ("POST", V + "/retire", "studio.promote", "studio.retire"),
    ("POST", V + "/disable", "studio.disable", "studio.disable"),
    ("GET", "/blocks/agent/{name}/impact", "studio.read", "studio.read"),
    ("GET", B + "/history", "studio.read", "studio.read"),
    ("GET", "/kill-switch", "studio.read", "studio.read"),
    ("PUT", "/kill-switch", "studio.promote", "studio.kill_switch"),
)


def _valid_path(p) -> bool:
    return (p.get("kind", "agent") in KINDS and bool(NAME.fullmatch(p.get("name", "a")))
            and bool(VERSION.fullmatch(p.get("v", "v000"))))


def build_lifecycle_router(client: httpx.AsyncClient | None, clock=time.time) -> APIRouter:
    """The lifecycle routes, and the password step-up the studio policy asks for on live changes. `clock` is wall time:
    the studio compares the step-up stamp with its own wall clock."""
    r = APIRouter(prefix="/api/studio")

    async def read_body(request: Request, cap: int) -> bytes:
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > cap:
            raise ApiError(413, "body_too_large", "The request body is too large.")
        raw = await request.body()
        if len(raw) > cap:
            raise ApiError(413, "body_too_large", "The request body is too large.")
        return raw

    async def forward(request: Request, who: Subject, method: str, tail: str, verb: str, raw: bytes | None, plain: bool = False, quiet: bool = False):
        """One audited call to the studio at LC_BASE + tail: (status, masked json, etag or None). A step-up grant is bound to
        the browser's own method, path, If-Match and body as digested above (the body is `raw`, as forwarded)."""
        ctx = request.app.state.ctx
        if not quiet:
            await audit_off(ctx, who.user.id, verb, request.url.path, "attempt", "ok")
        if client is None:
            raise ApiError(503, "not_configured", "The studio is not configured on this server.")
        headers = {}
        for k, rx in FORWARD.items():
            if (x := request.headers.get(k)) is not None and rx.fullmatch(x.strip()):
                headers[k] = x.strip()
        # this exact request, as forwarded: a grant minted for it pays for it once (stepup.py)
        challenge = None if method == "GET" else grants.digest(who.user.name, method, request.url.path,
                                                               headers.get("if-match", ""), raw or b"")
        paid = challenge is not None and await run_in_threadpool(
            grants.consume, ctx.sessions.path, who.user.id, who.sid, challenge, clock())
        headers["X-Synapse-Staff"] = f"{who.user.name};{staff_roles(who)};{repr(clock()) if paid else ''}"
        if raw:
            headers["Content-Type"] = "application/json"
        params = {k: x for k, x in request.query_params.items() if k in QUERY and QUERY[k].fullmatch(x)}
        try:
            res = await client.request(method, LC_BASE + tail, content=raw, headers=headers, params=params)
        except httpx.HTTPError:
            raise ApiError(503, "dependency_down", "The studio is not available right now.") from None
        outcome = "ok" if res.status_code < 400 else "denied" if res.status_code in (401, 403) else "error"
        try:
            if not quiet:
                await asyncio.to_thread(ctx.audit.write, who.user.id, verb, request.url.path, outcome, reason=str(res.status_code), role=",".join(who.user.all_roles))
        except Exception as e:  # best effort: the studio has already acted
            log.error(json.dumps({"event": "audit_unavailable", "error_type": type(e).__name__}))
        if res.status_code >= 400:
            raise studio_error(res, challenge)
        try:
            data = res.json()
            if not plain:
                data = lc_mask(data)
        except ValueError:
            raise ApiError(502, "dependency_down", "The studio answered in an unexpected form.") from None
        etag = res.headers.get("etag", "")
        return res.status_code, data, etag if ETAG.fullmatch(etag) else None

    def make(method: str, path: str, action: str, verb: str):
        cap = DRAFT_CAP if (method, path) == ("PUT", B + "/draft") else BODY_CAP

        async def endpoint(request: Request, who: Subject = Depends(require(action))):
            if not _valid_path(request.path_params):
                raise ApiError(404, "not_found", NOT_FOUND)
            raw = await read_body(request, cap) if method != "GET" else None
            graphed = (method, path) == ("GET", V) and request.path_params["kind"] == "flow"  # B2c: a flow version also as a graph
            status, data, etag = await forward(request, who, method, request.url.path.removeprefix("/api/studio"), verb, raw, plain=graphed)
            if graphed:  # the graph comes from the body as stored (see draft_get); the body shown is masked
                data = {**lc_mask(data), "graph": graph_of(data.get("body"))}
            return Response(json.dumps(data), status, media_type="application/json", headers={"ETag": etag} if etag else None)
        endpoint.__name__ = "studio_" + re.sub(r"[^a-z]+", "_", f"{method} {path}".lower()).strip("_")  # unique operation ids
        return endpoint

    for method, path, action, verb in LIFECYCLE:
        r.add_api_route(path, make(method, path, action, verb), methods=[method])

    async def graph_body(request: Request) -> dict:
        """The `graph` of a JSON body, which only holds that: anything else is 422."""
        try:
            body = json.loads(await read_body(request, DRAFT_CAP))
        except ValueError:
            body = None
        if not isinstance(body, dict) or set(body) != {"graph"}:
            raise ApiError(422, "invalid_request", "The request has the wrong shape.")
        return body["graph"]

    @r.put("/drafts/flow/{name}")  # B2: save the canvas; the studio PUT draft answers 412 on a stale rev and 428 with no precondition
    async def put_flow_draft(name: str, request: Request, who: Subject = Depends(require("studio.build"))):
        if not NAME.fullmatch(name):
            raise ApiError(404, "not_found", NOT_FOUND)
        graph = await graph_body(request)
        try:
            doc = from_graph_view(graph)
        except (FlowFormatError, RecursionError):
            raise ApiError(422, "invalid_request", "The graph is not a flow the loader accepts.") from None
        if doc.flow != name:
            raise ApiError(422, "invalid_request", "The graph is for a different flow than the address.")
        raw = json.dumps({"body": body_of(doc)}).encode()
        status, data, etag = await forward(request, who, "PUT", f"/blocks/flow/{name}/draft", "studio.draft_save", raw)
        return Response(json.dumps(data), status, media_type="application/json", headers={"ETag": etag} if etag else None)

    cached: list = [0.0, None]  # [expires at, Catalogue]: the check path's copy, short-lived so a promoted tool shows within seconds

    async def studio_catalogue(request: Request, who: Subject, quiet: bool = False) -> Catalogue:
        if quiet and cached[1] is not None and clock() < cached[0]:
            return cached[1]
        _, c, _ = await forward(request, who, "GET", "/flow-catalogue", "studio.read", None, quiet=quiet)
        cat = Catalogue(tools=tuple(Tool(t["name"], frozenset(t["agents"]), frozenset(t["call_actions"])) for t in c["tools"]),
                        line_ids=frozenset(c["line_ids"]), runnable_actions=frozenset(c["runnable_actions"]),
                        agents=frozenset(c["agents"]))
        if quiet:
            cached[:] = [clock() + CHECK_CATALOGUE_TTL, cat]
        return cat

    @r.get("/flow-catalogue")  # B2b: the /api/catalogue shape, from the studio's active set
    async def flow_catalogue(request: Request, who: Subject = Depends(require("studio.read"))):
        return flow_palette(PROMPTS_ROOT, await studio_catalogue(request, who))

    # B2b: the /api/flows/validate shape, against the studio's catalogue. Read-only and debounced per edit: like validate it writes
    # no audit row, and it has its own bucket so a run of checks never starves Save or the chat.
    check_limit = (RateLimit(clock, limit=CHECKS_PER_MINUTE), "Too many checks. Try again in a minute.")

    @r.post("/flow-check")
    async def flow_check(request: Request, who: Subject = Depends(require("studio.build", own=check_limit))):
        graph = await graph_body(request)
        _, issues, coverage = publish_check(graph, await studio_catalogue(request, who, quiet=True))
        return {"ok": not issues, "issues": issues, "coverage": coverage}

    def _stepup(ctx, who: Subject, body: StepUpBody, device: str):
        u = who.user
        dev = ctx.throttle.device_bucket(u.id, device)
        busy = _guarded(ctx, u.id, str(u.id), dev)  # the same bucket and scrypt slot as a password change
        if busy is not None:
            audit(ctx, u.id, "studio.stepup", "stepup", "denied", "locked")
            return busy
        try:
            ok = ctx.users.verify(u.name, body.password) is not None
        finally:
            ctx.slots.release()
        if not ok:
            ctx.throttle.fail(str(u.id), dev)
            audit(ctx, u.id, "studio.stepup", "stepup", "failure", "sign_in_failed")
            raise ApiError(401, "invalid_credentials", BAD_LOGIN)
        ctx.throttle.clear(str(u.id), dev)
        audit(ctx, u.id, "studio.stepup", "stepup", "success", "ok")  # fail closed: no row, no grant
        grants.mint(ctx.sessions.path, u.id, who.sid, body.challenge, clock())
        return {"expires_in_seconds": int(grants.TTL)}

    @r.post("/stepup", responses={401: {}, 429: {}},
            openapi_extra={"requestBody": {"required": True, "content": {"application/json": {"schema": StepUpBody.model_json_schema()}}}})
    async def stepup(request: Request, who: Subject = Depends(require("studio.stepup"))):
        ctx = request.app.state.ctx
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > STEPUP_CAP:
            raise ApiError(413, "body_too_large", "The request body is too large.")
        body = _read_login(ctx, request, await request.body(), StepUpBody)
        return await run_in_threadpool(_stepup, ctx, who, body, request.cookies.get(DEVICE_COOKIE, ""))

    return r
