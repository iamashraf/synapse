"""Login, logout, /api/me and the require() guard."""
import hashlib
import hmac
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Protocol

from fastapi import APIRouter, Depends, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, ValidationError

from .audit import AuditWriter
from .authz import authorize, nav, permissions
from .routes_table import ROLE_ACTIONS, SIGNED_IN
from .errors import ApiError, error_response
from .sessions import Sessions
from .throttle import ANON, RateLimit, Throttle
from .users import User, Users, fold

log = logging.getLogger("synapse.console")
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
BAD_LOGIN = "That username and password do not match."
LOGIN_BODY_MAX = 1024
SCRYPT_SLOTS = 4
DEVICE_COOKIE = "syn_dev"
DEVICE_MAX_AGE = 90 * 86400


class SecondFactor(Protocol):
    def required(self, user: User) -> bool: ...


class NoSecondFactor:
    def required(self, user: User) -> bool:
        return False


@dataclass
class Ctx:
    users: Users
    sessions: Sessions
    throttle: Throttle
    audit: AuditWriter
    second_factor: SecondFactor
    secure_cookie: bool
    origins: frozenset = frozenset()  # exact Origin values a login may come from
    limiter: RateLimit = field(default_factory=lambda: RateLimit(time.time))  # state-changing requests, per session
    slots: threading.BoundedSemaphore = field(default_factory=lambda: threading.BoundedSemaphore(SCRYPT_SLOTS))

    @property
    def cookie_name(self) -> str:
        return "__Host-session" if self.secure_cookie else "session"


@dataclass(frozen=True)
class Subject:
    user: User
    sid: str
    csrf: str


def _ctx(request: Request) -> Ctx:
    return request.app.state.ctx


def audit(ctx: Ctx, actor, action, resource, outcome, reason=None) -> None:
    """Write one audit row. A failed write fails the request closed: 503, nothing else happens."""
    try:
        ctx.audit.write(actor, action, resource, outcome, reason=reason)
    except Exception as e:
        log.error(json.dumps({"event": "audit_unavailable", "error_type": type(e).__name__}))
        raise ApiError(503, "audit_unavailable", "The request cannot be recorded right now.") from None


def origin_ok(ctx: Ctx, request: Request) -> bool:
    """The one same-origin rule, used by login and by every state-changing route."""
    return (request.headers.get("origin") in ctx.origins
            and request.headers.get("sec-fetch-site", "same-origin") == "same-origin")


def require(action: str):
    """Dependency: session (401), CSRF on non-GET (403 csrf_invalid), then authorize (403 forbidden).
    The action must be one the route table knows."""
    if action not in ROLE_ACTIONS and action not in SIGNED_IN:
        raise ValueError(f"unknown action {action!r}: add it to routes_table")

    def dep(request: Request) -> Subject:
        ctx = _ctx(request)
        sid = request.cookies.get(ctx.cookie_name, "")
        s = ctx.sessions.lookup(sid)
        user = ctx.users.get(s.user_id) if s else None  # get() is None for a disabled user
        if not s or not user:
            raise ApiError(401, "unauthenticated", "Sign in to continue.")
        if request.method not in SAFE_METHODS:
            if not origin_ok(ctx, request):
                audit(ctx, user.id, "csrf", request.url.path, "denied", "csrf_invalid")
                raise ApiError(403, "csrf_invalid", "The request could not be verified. Reload the page and try again.")
            sent = request.headers.get("x-csrf-token", "")
            if not hmac.compare_digest(sent.encode(), s.csrf.encode()):
                audit(ctx, user.id, "csrf", request.url.path, "denied", "csrf_invalid")
                raise ApiError(403, "csrf_invalid", "The request could not be verified. Reload the page and try again.")
            if not ctx.limiter.allow(sid):
                audit(ctx, user.id, action, request.url.path, "denied", "rate_limit")
                raise ApiError(429, "rate_limited", "Too many requests. Try again in a minute.", headers={"Retry-After": "60"})
        if action in ROLE_ACTIONS:
            d = authorize(user, action, {"owner_id": user.id})  # own-only roles pass the guard; the handler checks the real owner
            if not d.allowed:
                audit(ctx, user.id, action, request.url.path, "denied", "denied")
                raise ApiError(403, "forbidden", "You are not allowed to do this.")
        return Subject(user, sid, s.csrf)
    dep.action = action
    return dep


class LoginBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    username: str
    password: str


def _read_login(ctx: Ctx, request: Request, raw: bytes) -> LoginBody:
    """The cheap checks that run before any scrypt."""
    if not origin_ok(ctx, request):
        raise ApiError(403, "forbidden", "This request did not come from the console.")
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise ApiError(400, "bad_request", "The request is not valid.")
    if len(raw) > LOGIN_BODY_MAX:
        raise ApiError(413, "body_too_large", "The request body is too large.")
    try:
        return LoginBody.model_validate(json.loads(raw))
    except (ValueError, ValidationError):  # no details: they could echo what was typed
        raise ApiError(422, "invalid_request", "The request has the wrong shape.") from None


def _attempt(ctx: Ctx, body: LoginBody, device: str, replace: str | None):
    uid = ctx.users.find(body.username)
    # an unknown name gets a bucket too (keyed by a hash, never stored in the audit), so both answer alike
    who = str(uid) if uid else "x" + hashlib.sha256(fold(body.username).encode()).hexdigest()[:16]
    dev = ctx.throttle.device_bucket(uid, device) if uid else ANON
    wait = ctx.throttle.retry_after(who, dev)
    if wait:
        audit(ctx, uid, "login", "session", "denied", "locked")
        e = error_response(429, "rate_limited", "Too many sign-in attempts. Try again later.")
        e.headers["Retry-After"] = str(wait)
        return e
    if not ctx.slots.acquire(blocking=False):
        e = error_response(429, "rate_limited", "The server is busy. Try again in a few seconds.")
        e.headers["Retry-After"] = "5"
        return e
    try:
        user = ctx.users.verify(body.username, body.password)
    finally:
        ctx.slots.release()
    if user is None:
        ctx.throttle.fail(who, dev)
        audit(ctx, uid, "login", "session", "failure", "sign_in_failed")
        raise ApiError(401, "invalid_credentials", BAD_LOGIN)
    ctx.throttle.clear(who, dev)
    if ctx.second_factor.required(user):
        audit(ctx, user.id, "login", "session", "second_factor_required", "ok")
        return JSONResponse({"second_factor": "totp"})  # the second step is not built; no session is issued
    sid, _ = ctx.sessions.create(user.id, replace=replace)
    try:
        audit(ctx, user.id, "login", "session", "success", "ok")
    except ApiError:
        ctx.sessions.destroy(sid)
        raise
    out = Response(status_code=204)
    out.set_cookie(ctx.cookie_name, sid, httponly=True, samesite="strict", secure=ctx.secure_cookie, path="/")
    out.set_cookie(DEVICE_COOKIE, ctx.throttle.new_device(user.id, device), max_age=DEVICE_MAX_AGE, httponly=True,
                   samesite="strict", secure=ctx.secure_cookie, path="/")
    return out


def build_router() -> APIRouter:
    r = APIRouter(prefix="/api")

    @r.post("/login", status_code=204, responses={200: {"description": "A second step is needed"}, 401: {}, 429: {}},
            openapi_extra={"requestBody": {"required": True, "content": {"application/json": {"schema": LoginBody.model_json_schema()}}}})
    async def login(request: Request):
        ctx = _ctx(request)
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > LOGIN_BODY_MAX:  # refuse before reading
            raise ApiError(413, "body_too_large", "The request body is too large.")
        body = _read_login(ctx, request, await request.body())
        return await run_in_threadpool(_attempt, ctx, body, request.cookies.get(DEVICE_COOKIE, ""),
                                       request.cookies.get(ctx.cookie_name))

    @r.post("/logout", status_code=204)
    def logout(request: Request, who: Subject = Depends(require("session.logout"))):
        ctx = _ctx(request)
        ctx.sessions.destroy(who.sid)
        audit(ctx, who.user.id, "logout", "session", "success", "ok")
        out = Response(status_code=204)
        out.delete_cookie(ctx.cookie_name, httponly=True, samesite="strict", secure=ctx.secure_cookie, path="/")
        return out

    @r.get("/me")
    def me(who: Subject = Depends(require("session.read"))):
        u = who.user
        return {"user": {"id": str(u.id), "name": u.name, "role": u.role}, "permissions": permissions(u.role), "nav": nav(u.role),
                "live_updates": True, "csrf": who.csrf}

    return r
