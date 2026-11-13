"""Login, logout, /api/me and the require() guard."""
import hashlib
import hmac
import ipaddress
from dataclasses import dataclass
from typing import Protocol

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .audit import AuditWriter
from .authz import authorize, permissions
from .errors import ApiError, error_response
from .sessions import Sessions
from .throttle import Throttle
from .users import User, Users, fold

SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
BAD_LOGIN = "That username and password do not match."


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

    @property
    def cookie_name(self) -> str:
        return "__Host-session" if self.secure_cookie else "session"


@dataclass(frozen=True)
class Subject:
    user: User
    sid: str
    csrf: str


def source_bucket(host: str) -> str:
    """IPv4 /24 or IPv6 /64, so the audit trail names an area and not a person."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host or "unknown"
    return str(ipaddress.ip_network(f"{ip}/{24 if ip.version == 4 else 64}", strict=False))


def _fingerprint(name: str) -> str:
    return "sha256:" + hashlib.sha256(fold(name).encode()).hexdigest()[:12]


def _ctx(request: Request) -> Ctx:
    return request.app.state.ctx


def require(action: str | None = None, resource: dict | None = None):
    """Dependency: session (401), CSRF on non-GET (403 csrf_invalid), then authorize (403 forbidden)."""
    def dep(request: Request) -> Subject:
        ctx = _ctx(request)
        sid = request.cookies.get(ctx.cookie_name, "")
        s = ctx.sessions.lookup(sid)
        user = ctx.users.get(s.user_id) if s else None
        if not s or not user:
            raise ApiError(401, "unauthenticated", "Sign in to continue.")
        if request.method not in SAFE_METHODS:
            sent = request.headers.get("x-csrf-token", "")
            if not hmac.compare_digest(sent.encode(), s.csrf.encode()):
                ctx.audit.write(user.name, "csrf", request.url.path, "denied")
                raise ApiError(403, "csrf_invalid", "The request could not be verified. Reload the page and try again.")
        if action is not None:
            d = authorize(user, action, resource)
            if not d.allowed:
                ctx.audit.write(user.name, action, request.url.path, "denied", detail={"reason": d.reason})
                raise ApiError(403, "forbidden", "You are not allowed to do this.")
        return Subject(user, sid, s.csrf)
    return dep


class LoginBody(BaseModel):
    username: str
    password: str


def build_router() -> APIRouter:
    from fastapi import Depends
    r = APIRouter(prefix="/api")

    @r.post("/login", status_code=204, responses={200: {"description": "A second step is needed"}, 401: {}, 429: {}})
    def login(body: LoginBody, request: Request, response: Response):
        ctx = _ctx(request)
        host = request.client.host if request.client else "unknown"
        bucket = source_bucket(host)
        ukey, ikey = "u:" + _fingerprint(body.username), "ip:" + host
        wait = ctx.throttle.retry_after([ukey, ikey])
        if wait:
            ctx.audit.write(_fingerprint(body.username), "login", "session", "throttled", detail={"source": bucket})
            e = error_response(429, "rate_limited", "Too many sign-in attempts. Try again later.")
            e.headers["Retry-After"] = str(wait)
            return e
        user = ctx.users.verify(body.username, body.password)
        if user is None:
            ctx.throttle.fail([ukey, ikey])
            ctx.audit.write(_fingerprint(body.username), "login", "session", "failure", detail={"source": bucket})
            raise ApiError(401, "invalid_credentials", BAD_LOGIN)
        ctx.throttle.clear(ukey)
        if ctx.second_factor.required(user):
            ctx.audit.write(user.name, "login", "session", "second_factor_required", detail={"source": bucket})
            return JSONResponse({"second_factor": "totp"})  # the second step is not built; no session is issued
        sid, _ = ctx.sessions.create(user.id, replace=request.cookies.get(ctx.cookie_name))
        ctx.audit.write(user.name, "login", "session", "success", detail={"source": bucket})
        out = Response(status_code=204)
        out.set_cookie(ctx.cookie_name, sid, httponly=True, samesite="strict", secure=ctx.secure_cookie, path="/")
        return out

    @r.post("/logout", status_code=204)
    def logout(request: Request, who: Subject = Depends(require())):
        ctx = _ctx(request)
        ctx.sessions.destroy(who.sid)
        ctx.audit.write(who.user.name, "logout", "session", "success")
        out = Response(status_code=204)
        out.delete_cookie(ctx.cookie_name, httponly=True, samesite="strict", secure=ctx.secure_cookie, path="/")
        return out

    @r.get("/me")
    def me(who: Subject = Depends(require())):
        u = who.user
        return {"user": {"id": u.id, "name": u.name, "role": u.role}, "permissions": permissions(u.role), "csrf": who.csrf}

    return r
