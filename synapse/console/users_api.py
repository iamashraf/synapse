"""User management routes (contract v1.6a/b). The hierarchy lives in authz.py; every change writes an audit row first.

An invite code is shown once, in the create or reset response, and nowhere else: not stored, logged or audited.
"""
import re
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict

from . import authz
from .auth import Subject, _ctx, audit, require
from .errors import ApiError
from .masking import check_models, safe
from .users import ROLES, LastSuperuser, User

NAME = re.compile(r"[a-z0-9._-]{3,32}")
Role = Literal["superuser", "admin", "supervisor", "agent"]
Stamp = safe(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z")
Action = Literal["disable", "enable", "reset_password"]


class UserItem(BaseModel):
    id: safe(r"\d{1,12}")
    staff_id: safe(r"[a-z]{2,5}-\d{4,}")
    name: safe(r"[a-z0-9._-]{1,64}")
    role: Role
    roles: list[Role]
    status: Literal["invited", "active", "disabled"]
    disabled: bool
    must_change_password: bool
    created_at: Stamp
    invite_expires_at: Stamp | None = None
    can: list[Action]


class UserList(BaseModel):
    items: list[UserItem]
    next: None = None


class UserOne(BaseModel):
    user: UserItem


class Invite(BaseModel):
    code: safe(r"[A-HJKMNP-Z2-9]{4}(-[A-HJKMNP-Z2-9]{4}){3}")
    expires_at: Stamp


class UserInvited(BaseModel):
    user: UserItem
    invite: Invite


MODELS = [UserList, UserOne, UserInvited]
check_models(MODELS)


class CreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str
    role: str | None = None
    roles: list[str] | None = None


class RolesBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    roles: list[str]


def _ts(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _can(me: User, target: User, status: str) -> list[str]:
    if not authz.controls(me.all_roles, target.all_roles) or target.id == me.id:
        return []
    return ["disable", "reset_password"] if status == "active" else ["enable", "reset_password"] if status == "disabled" \
        else ["disable", "reset_password"]


def _item(ctx, me: User, target: User, status: str, created: float) -> dict:
    exp = ctx.users.invite_expiry(target.id) if status == "invited" else None
    return {"id": str(target.id), "staff_id": target.staff_id, "name": target.name, "role": target.role,
            "roles": list(target.all_roles), "status": status, "disabled": status == "disabled",
            "must_change_password": target.must_change_password, "created_at": _ts(created),
            "invite_expires_at": _ts(exp) if exp else None, "can": _can(me, target, status)}


def _one(ctx, me: User, uid: int) -> dict:
    return next(_item(ctx, me, u, st, at) for u, st, at in ctx.users.all() if u.id == uid)


def _target(ctx, who: Subject, raw: str) -> User:
    """The user, or a 404 that is the same for unknown, malformed and not-visible ids (a supervisor sees agents and themself)."""
    t = ctx.users.get_any(int(raw)) if raw.isdigit() and len(raw) <= 12 else None
    if t is None or (t.id != who.user.id and authz.highest(who.user.all_roles) == "supervisor" and t.role != "agent"):
        raise ApiError(404, "not_found", "Nothing was found here.")
    return t


def _denied(ctx, who: Subject, resource: str) -> ApiError:
    audit(ctx, who.user.staff_id, "users.denied", resource, "refused", "role_denied")
    return ApiError(403, "forbidden", "You are not allowed to do this.")


def _done(ctx, who: Subject, action: str, res: str, reason: str) -> None:
    try:
        audit(ctx, who.user.staff_id, action, res, "success", reason)
    except ApiError:
        pass  # the attempt row is written and the change is done: a lost success row must not hide an invite code


def build_router() -> APIRouter:
    r = APIRouter(prefix="/api/users")

    @r.get("", response_model=UserList)
    def list_users(request: Request, who: Subject = Depends(require("users.read"))):
        ctx = _ctx(request)
        sup = authz.highest(who.user.all_roles) == "supervisor"
        return {"items": [_item(ctx, who.user, u, st, at) for u, st, at in ctx.users.all() if not sup or u.role == "agent"]}

    @r.post("", status_code=201, response_model=UserInvited)
    def create(body: CreateBody, request: Request, who: Subject = Depends(require("users.create"))):
        ctx = _ctx(request)
        asked = body.roles if body.roles is not None else [body.role] if body.role is not None else []
        if not asked or any(x not in ROLES for x in asked):
            raise ApiError(400, "invalid_role", "That role is not valid.")
        if not authz.can_create(who.user.all_roles, asked):
            raise _denied(ctx, who, "user")
        if not NAME.fullmatch(body.name):
            raise ApiError(400, "invalid_name", "Use 3 to 32 characters: a-z, 0-9, dot, dash, underscore.")
        if ctx.users.find(body.name) is not None:
            raise ApiError(409, "name_taken", "That name is taken.")
        audit(ctx, who.user.staff_id, "users.create", "user", "attempt", "ok")
        try:
            t = ctx.users.create_invited(body.name, "", asked)
        except ValueError:
            raise ApiError(409, "name_taken", "That name is taken.") from None
        _done(ctx, who, "users.create", f"user:{t.staff_id}", "user_created")
        code, exp = ctx.users.invite(t.id, ctx.sessions.clock())
        _done(ctx, who, "invites.create", f"user:{t.staff_id}", "invite_created")
        return {"user": _one(ctx, who.user, t.id), "invite": {"code": code, "expires_at": _ts(exp)}}

    def change(request, who, raw, action, need):
        """The shared front of disable / enable / reset: visible target, hierarchy, attempt row."""
        ctx = _ctx(request)
        t = _target(ctx, who, raw)
        res = f"user:{t.staff_id}"
        if action == "users.disable" and t.id == who.user.id:
            audit(ctx, who.user.staff_id, action, res, "refused", "role_denied")
            raise ApiError(409, "cannot_disable_self", "You cannot disable yourself.")
        if not authz.controls(who.user.all_roles, t.all_roles) or t.id == who.user.id:
            raise _denied(ctx, who, res)
        audit(ctx, who.user.staff_id, action, res, "attempt", "ok")
        return ctx, t, res

    @r.post("/{id}/disable", response_model=UserOne)
    def disable(id: str, request: Request, who: Subject = Depends(require("users.disable"))):
        ctx, t, res = change(request, who, id, "users.disable", None)
        try:
            ctx.users.disable(t.id)
        except LastSuperuser:
            audit(ctx, who.user.staff_id, "users.disable", res, "refused", "last_superuser")
            raise ApiError(409, "last_superuser", "The last active superuser cannot be disabled.") from None
        _done(ctx, who, "users.disable", res, "user_disabled")
        return {"user": _one(ctx, who.user, t.id)}

    @r.post("/{id}/enable", response_model=UserOne)
    def enable(id: str, request: Request, who: Subject = Depends(require("users.disable"))):
        ctx, t, res = change(request, who, id, "users.enable", None)
        ctx.users.enable(t.id)
        _done(ctx, who, "users.enable", res, "user_enabled")
        return {"user": _one(ctx, who.user, t.id)}

    @r.post("/{id}/reset-password", response_model=UserInvited)
    def reset(id: str, request: Request, who: Subject = Depends(require("users.reset"))):
        ctx, t, res = change(request, who, id, "users.reset", None)
        ctx.users.reset_to_invited(t.id)
        ctx.throttle.unlock(t.id)
        _done(ctx, who, "users.reset", res, "password_reset")
        code, exp = ctx.users.invite(t.id, ctx.sessions.clock())
        _done(ctx, who, "invites.create", res, "invite_created")
        return {"user": _one(ctx, who.user, t.id), "invite": {"code": code, "expires_at": _ts(exp)}}

    @r.post("/{id}/roles", response_model=UserOne)
    def roles(id: str, body: RolesBody, request: Request, who: Subject = Depends(require("users.create"))):
        ctx, t, res = change(request, who, id, "users.roles", None)
        if not body.roles or any(x not in ROLES for x in body.roles):
            raise ApiError(400, "invalid_role", "That role is not valid.")
        new, me = set(body.roles), authz.highest(who.user.all_roles)
        below = {x for x in new if ROLES.index(x) < ROLES.index(me) or x in t.all_roles}
        if new != below or authz.highest(new) != t.role:  # nothing at or above the caller unless held; no promotion, no demotion of the top
            raise _denied(ctx, who, res)
        ctx.users.set_roles(t.id, sorted(new))
        _done(ctx, who, "users.roles", res, "roles_changed")
        return {"user": _one(ctx, who.user, t.id)}

    return r
