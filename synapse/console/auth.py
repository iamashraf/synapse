"""Login, logout, /api/me and the require() guard."""
import asyncio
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
from .authz import authorize, home, nav, permissions
from .routes_table import ROLE_ACTIONS, SIGNED_IN
from .errors import ApiError, error_response
from .sessions import Sessions
from .throttle import ANON, RateLimit, Throttle
from .users import User, Users, fold, password_reasons
from . import seedfile_cleanup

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
    origins: frozenset = frozenset()
    bootstrap_file: str | None = None
    limiter: RateLimit = field(default_factory=lambda: RateLimit(time.time))
    slots: threading.BoundedSemaphore = field(default_factory=lambda: threading.BoundedSemaphore(SCRYPT_SLOTS))

    def secure_for(self, request: Request) -> bool:
        """Secure when the console is set up for it, or when this request came in on a TLS front-door name (CONSOLE_PUBLIC_ORIGINS)
        while the base flag is off for the plain loopback port. The cookie name stays that of the base flag."""
        return self.secure_cookie or "https://" + request.headers.get("host", "") in self.origins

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


def audit(ctx: Ctx, actor, action, resource, outcome, reason=None, call_id=None, role=None) -> None:
    """Write one audit row. A failed write fails the request closed: 503, nothing else happens."""
    try:
        ctx.audit.write(actor, action, resource, outcome, call_id=call_id, reason=reason, **({"role": role} if role else {}))
    except Exception as e:
        log.error(json.dumps({"event": "audit_unavailable", "error_type": type(e).__name__}))
        raise ApiError(503, "audit_unavailable", "The request cannot be recorded right now.") from None


async def audit_off(ctx: Ctx, *a, **k) -> None:
    """audit() for async code: the write fsyncs under a lock, so it runs on a worker thread, never on the event loop."""
    await asyncio.to_thread(audit, ctx, *a, **k)


def signed_in(ctx: Ctx, who: "Subject") -> bool:
    """A stream's recheck: the session still valid and the user still enabled. Blocking sqlite: async code calls it via to_thread."""
    return ctx.sessions.peek(who.sid) and ctx.users.get(who.user.id) is not None


def origin_ok(ctx: Ctx, request: Request) -> bool:
    """The one same-origin rule, used by login and by every state-changing route."""
    return (request.headers.get("origin") in ctx.origins
            and request.headers.get("sec-fetch-site", "same-origin") == "same-origin")


def require(action: str, own: tuple[RateLimit, str] | None = None):
    """Dependency: session (401), CSRF on non-GET (403 csrf_invalid), then authorize (403 forbidden).
    The action must be one the route table knows. `own` (a limiter and its 429 text) replaces the session's shared 30 a minute."""
    if action not in ROLE_ACTIONS and action not in SIGNED_IN:
        raise ValueError(f"unknown action {action!r}: add it to routes_table")

    def dep(request: Request) -> Subject:
        ctx = _ctx(request)
        sid = request.cookies.get(ctx.cookie_name, "")
        s = ctx.sessions.lookup(sid)
        user = ctx.users.get(s.user_id) if s else None
        if not s or not user:
            raise ApiError(401, "unauthenticated", "Sign in to continue.")
        if user.must_change_password and action not in SIGNED_IN:
            raise ApiError(403, "password_change_required", "Change your password to continue.")
        if request.method not in SAFE_METHODS:
            if not origin_ok(ctx, request):
                audit(ctx, user.staff_id, "csrf", request.url.path, "denied", "csrf_invalid")
                raise ApiError(403, "csrf_invalid", "The request could not be verified. Reload the page and try again.")
            sent = request.headers.get("x-csrf-token", "")
            if not hmac.compare_digest(sent.encode(), s.csrf.encode()):
                audit(ctx, user.staff_id, "csrf", request.url.path, "denied", "csrf_invalid")
                raise ApiError(403, "csrf_invalid", "The request could not be verified. Reload the page and try again.")
            limiter, words = own or (ctx.limiter, "Too many requests. Try again in a minute.")
            if not limiter.allow(sid):
                audit(ctx, user.staff_id, action, request.url.path, "denied", "rate_limit")
                raise ApiError(429, "rate_limited", words, headers={"Retry-After": "60"})
        if action in ROLE_ACTIONS:
            d = authorize(user, action, {"owner_id": user.id})  # own-only roles pass the guard; the handler checks the real owner
            if not d.allowed:
                audit(ctx, user.staff_id, action, request.url.path, "denied", "denied")
                raise ApiError(403, "forbidden", "You are not allowed to do this.")
        return Subject(user, sid, s.csrf)
    dep.action = action
    return dep


class LoginBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    username: str
    password: str


class ActivateBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    username: str
    invite_code: str
    new_password: str


class PasswordBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    current: str
    new: str


def _read_login(ctx: Ctx, request: Request, raw: bytes, model=LoginBody):
    """The cheap checks that run before any scrypt."""
    if not origin_ok(ctx, request):
        raise ApiError(403, "forbidden", "This request did not come from the console.")
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise ApiError(400, "bad_request", "The request is not valid.")
    if len(raw) > LOGIN_BODY_MAX:
        raise ApiError(413, "body_too_large", "The request body is too large.")
    try:
        return model.model_validate(json.loads(raw))
    except (ValueError, ValidationError):  # no details: they could echo what was typed
        raise ApiError(422, "invalid_request", "The request has the wrong shape.") from None


def _locked(ctx: Ctx, actor, wait: int):
    audit(ctx, actor, "login", "session", "denied", "locked")
    e = error_response(429, "rate_limited", "Too many sign-in attempts. Try again later.")
    e.headers["Retry-After"] = str(max(wait, 1))
    return e


def _attempt(ctx: Ctx, body: LoginBody, device: str, replace: str | None, secure: bool):
    uid = ctx.users.find(body.username)
    actor = ctx.users.get_any(uid).staff_id if uid else None
    # an unknown name gets a bucket too (keyed by a hash, never stored in the audit), so both answer alike
    who = str(uid) if uid else "x" + hashlib.sha256(fold(body.username).encode()).hexdigest()[:16]
    dev = ctx.throttle.device_bucket(uid, device) if uid else ANON
    wait = ctx.throttle.retry_after(who, dev)
    if wait:
        return _locked(ctx, actor, wait)
    if not ctx.slots.acquire(blocking=False):
        e = error_response(429, "rate_limited", "The server is busy. Try again in a few seconds.")
        e.headers["Retry-After"] = "5"
        return e
    try:
        user, stored = ctx.users.check(body.username, body.password)
    finally:
        ctx.slots.release()
    if user is None:
        ctx.throttle.fail(who, dev)
        audit(ctx, actor, "login", "session", "failure", "sign_in_failed")
        raise ApiError(401, "invalid_credentials", BAD_LOGIN)
    if not ctx.throttle.clear(who, dev):  # a parallel wrong guess locked the bucket during this compare: the lock stands
        return _locked(ctx, actor, ctx.throttle.retry_after(who, dev))
    if ctx.second_factor.required(user):
        audit(ctx, user.staff_id, "login", "session", "second_factor_required", "ok")
        return JSONResponse({"second_factor": "totp"})
    made = ctx.sessions.create(user.id, replace=replace, pwhash=stored)
    if made is None:  # the password changed (or the user was disabled) after the compare: nothing is issued
        audit(ctx, user.staff_id, "login", "session", "failure", "sign_in_failed")
        raise ApiError(401, "invalid_credentials", BAD_LOGIN)
    sid, _ = made
    try:
        audit(ctx, user.staff_id, "login", "session", "success", "ok")
    except ApiError:
        ctx.sessions.destroy(sid)
        raise
    out = Response(status_code=204)
    out.set_cookie(ctx.cookie_name, sid, httponly=True, samesite="strict", secure=secure, path="/")
    out.set_cookie(DEVICE_COOKIE, ctx.throttle.new_device(user.id, device), max_age=DEVICE_MAX_AGE, httponly=True,
                   samesite="strict", secure=secure, path="/")
    return out


BAD_INVITE = "That invitation is not valid."
BUSY = "The server is busy. Try again in a few seconds."


def _guarded(ctx: Ctx, key: str, dev: str, actor, action: str, resource: str):
    """The throttle check and the scrypt slot every password-grade attempt shares with login: a 429 response, or None. A refusal is audited here."""
    wait = ctx.throttle.retry_after(key, dev)
    if wait:
        audit(ctx, actor, action, resource, "denied", "locked")
        e = error_response(429, "rate_limited", "Too many attempts. Try again later.")
        e.headers["Retry-After"] = str(wait)
        return e
    if not ctx.slots.acquire(blocking=False):
        audit(ctx, actor, action, resource, "denied", "rate_limit")
        e = error_response(429, "rate_limited", BUSY)
        e.headers["Retry-After"] = "5"
        return e
    return None


def _activate(ctx: Ctx, body: ActivateBody):
    uid = ctx.users.find(body.username)
    who = "inv:" + (str(uid) if uid else "x" + hashlib.sha256(fold(body.username).encode()).hexdigest()[:16])
    busy = _guarded(ctx, who, ANON, None, "invite.use", "invite")
    if busy is not None:
        return busy
    sid = ctx.users.get_any(uid).staff_id if uid else None
    try:  # the success row is written inside the activation transaction: if it fails, the password is not set
        res = ctx.users.activate(body.username, body.invite_code, body.new_password, ctx.sessions.clock(),
                                 lambda: audit(ctx, sid, "invite.use", f"user:{sid}", "success", "invite_used"))
    finally:
        ctx.slots.release()
    if res == "invalid":
        ctx.throttle.fail(who, ANON)
        audit(ctx, None, "invite.use", "invite", "refused", "invite_refused")  # no user text, not even a hash of it
        raise ApiError(401, "invalid_invite", BAD_INVITE)
    if res == "weak":
        raise ApiError(400, "weak_password", "That password is not strong enough.",
                       {"reasons": password_reasons(body.username, body.new_password)})
    ctx.throttle.clear(who, ANON)
    return Response(status_code=204)


def _change_password(ctx: Ctx, who: Subject, body: PasswordBody, device: str, secure: bool):
    u = who.user
    dev = ctx.throttle.device_bucket(u.id, device)
    busy = _guarded(ctx, str(u.id), dev, u.staff_id, "password.change", f"user:{u.staff_id}")
    if busy is not None:
        return busy
    new_hash = None
    try:
        ok, stored = ctx.users.check(u.name, body.current)
        reasons = password_reasons(u.name, body.new, body.current) if ok else []
        if ok and not reasons:
            audit(ctx, u.staff_id, "password.change", f"user:{u.staff_id}", "attempt", "ok")
            # ends every session of the user, this one included; refused if an admin changed the password since the compare
            new_hash = ctx.users.set_password(u.id, body.new, expect=stored)
    finally:
        ctx.slots.release()
    if not ok:
        ctx.throttle.fail(str(u.id), dev)
        audit(ctx, u.staff_id, "password.change", f"user:{u.staff_id}", "failure", "sign_in_failed")
        raise ApiError(401, "invalid_credentials", BAD_LOGIN)
    ctx.throttle.clear(str(u.id), dev)
    if reasons:
        raise ApiError(400, "weak_password", "That password is not strong enough.", {"reasons": reasons})
    made = ctx.sessions.create(u.id, pwhash=new_hash) if new_hash else None
    if made is None:
        audit(ctx, u.staff_id, "password.change", f"user:{u.staff_id}", "failure", "sign_in_failed")
        raise ApiError(401, "unauthenticated", "Sign in to continue.")
    sid, _ = made
    try:
        audit(ctx, u.staff_id, "password.change", f"user:{u.staff_id}", "success", "password_changed")
    except ApiError:
        pass  # the attempt row is written and the change is done: do not lose the new session
    if u.role == "superuser" and u.name == "superuser":
        seedfile_cleanup.after_first_change(ctx.bootstrap_file)
    out = Response(status_code=204)
    out.set_cookie(ctx.cookie_name, sid, httponly=True, samesite="strict", secure=secure, path="/")
    return out


def build_router() -> APIRouter:
    r = APIRouter(prefix="/api")

    @r.post("/login", status_code=204, responses={200: {"description": "A second step is needed"}, 401: {}, 429: {}},
            openapi_extra={"requestBody": {"required": True, "content": {"application/json": {"schema": LoginBody.model_json_schema()}}}})
    async def login(request: Request):
        ctx = _ctx(request)
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > LOGIN_BODY_MAX:
            raise ApiError(413, "body_too_large", "The request body is too large.")
        body = _read_login(ctx, request, await request.body())
        return await run_in_threadpool(_attempt, ctx, body, request.cookies.get(DEVICE_COOKIE, ""),
                                       request.cookies.get(ctx.cookie_name), ctx.secure_for(request))

    @r.post("/logout", status_code=204)
    def logout(request: Request, who: Subject = Depends(require("session.logout"))):
        ctx = _ctx(request)
        secure = ctx.secure_for(request)
        ctx.sessions.destroy(who.sid)
        audit(ctx, who.user.staff_id, "logout", "session", "success", "ok")
        out = Response(status_code=204)
        out.delete_cookie(ctx.cookie_name, httponly=True, samesite="strict", secure=secure, path="/")
        return out

    @r.get("/me")
    def me(who: Subject = Depends(require("session.read"))):
        u = who.user
        return {"user": {"id": str(u.id), "staff_id": u.staff_id, "name": u.name, "role": u.role, "roles": list(u.all_roles)},
                "must_change_password": u.must_change_password, "home": home(u.all_roles), "permissions": permissions(u.all_roles), "nav": nav(u.all_roles),
                "live_updates": True, "csrf": who.csrf}

    @r.post("/me/password", status_code=204, responses={400: {}, 401: {}, 429: {}},
            openapi_extra={"requestBody": {"required": True, "content": {"application/json": {"schema": PasswordBody.model_json_schema()}}}})
    async def password(request: Request, who: Subject = Depends(require("session.password"))):
        ctx = _ctx(request)
        body = _read_login(ctx, request, await request.body(), PasswordBody)
        return await run_in_threadpool(_change_password, ctx, who, body, request.cookies.get(DEVICE_COOKIE, ""), ctx.secure_for(request))

    @r.post("/activate", status_code=204, responses={400: {}, 401: {}, 429: {}},
            openapi_extra={"requestBody": {"required": True, "content": {"application/json": {"schema": ActivateBody.model_json_schema()}}}})
    async def activate(request: Request):
        ctx = _ctx(request)
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > LOGIN_BODY_MAX:
            raise ApiError(413, "body_too_large", "The request body is too large.")
        body = _read_login(ctx, request, await request.body(), ActivateBody)
        # keyed on the name: behind the TLS proxy every peer address is the proxy's, so an address key is one bucket for everyone
        if not ctx.limiter.allow("act:" + hashlib.sha256(fold(body.username).encode()).hexdigest()[:16]):
            e = error_response(429, "rate_limited", "Too many attempts. Try again later.")
            e.headers["Retry-After"] = "60"
            return e
        return await run_in_threadpool(_activate, ctx, body)

    return r
