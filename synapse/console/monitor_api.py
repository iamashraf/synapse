"""The supervisor wall's reads: GET /api/team/presence, /api/queue/overview and /api/alerts, all from call-state's /staff/monitor.

Every field is format-checked or masked before it leaves (the models), and the team's members are the signed-in
supervisor's own team only. Nothing here is audited on success (polled reads); a call-state outage is one audit row and a 503.
"""
import asyncio
import json
import logging
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, ValidationError

from . import authz
from .auth import Subject, require
from .calls_api import CallsConfig, Id, Stamp, _cause, _down, _trace
from .callstate_client import CallStateDown
from .masking import Masked, check_models, safe
from .names import visible
from .target_alerts import TargetAlerts
from .worker_alerts import WorkerAlerts

log = logging.getLogger("synapse.console")
ACTION = "calls.watch"
UserId = safe(r"[A-Za-z0-9_.-]{1,64}")
Code = safe(r"[a-z_]{1,32}")
Presence = Literal["ready", "on_call", "wrap_up", "not_ready", "offline"]


class Member(BaseModel):
    id: UserId
    name: Masked
    presence: Presence
    since: Stamp
    call_id: safe(r"[0-9a-f]{32}", lenient=True) = None


class TeamQueue(BaseModel):
    id: safe(r"[A-Za-z0-9_.:-]{1,64}")
    name: Masked
    waiting: int
    oldest_wait_seconds: int
    target_seconds: int


class Consults(BaseModel):
    count: int | None = None
    answer_rate: float | None = None
    median_seconds: int | None = None


class Window(BaseModel):
    """Every measure is null when its denominator is 0 (no data), never 0. Rates are 0 to 1."""
    service_level: float | None = None
    asa_seconds: int | None = None
    handle_seconds: int | None = None
    escalation_rate: float | None = None
    containment_rate: float | None = None
    returned_to_ai: int | None = None
    consults: Consults | None = None


class Windows(BaseModel):
    hour: Window | None = None  # null: nothing was offered in the window
    today: Window | None = None


class TeamView(BaseModel):
    server_time: Stamp
    members: list[Member]
    queues: list[TeamQueue]
    metrics: Windows


class Waiting(BaseModel):
    id: Id
    call_id: Id
    caller_label: Masked
    reason: Code
    queue_name: Masked
    offered_to: safe(r"[A-Za-z0-9_.-]{1,64}", lenient=True) = None
    since: Stamp
    target_seconds: int | None = None  # the queue's service-level target


class Abandoned(BaseModel):
    """A caller who left while waiting for a person (last hour): the queue and the wait, no personal value."""
    id: Id
    call_id: Id
    caller_label: Masked
    queue_name: Masked
    waited_seconds: int
    at: Stamp


class Unstaffed(BaseModel):
    """Today's calls that found no one: nobody signed in, or the queue was closed for the hours."""
    nobody_signed_in: int = 0
    outside_hours: int = 0


class QueueView(BaseModel):
    waiting: list[Waiting]
    agents: list[Member]
    server_time: Stamp
    abandoned: list[Abandoned] = []
    unstaffed: Unstaffed = Unstaffed()


class Alert(BaseModel):
    """A call alert, or a service alert (call_id, caller_label and line all null): a problem with the service itself."""
    id: Id
    kind: Code
    call_id: Id | None = None
    caller_label: Masked | None = None
    line: Masked | None = None
    detail_code: safe(r"[a-z_]{1,32}", lenient=True) = None
    raised_at: Stamp
    waited_seconds: int | None = None
    queue: Masked | None = Field(None, exclude_if=lambda v: v is None)  # the queue a nobody_ready or call_abandoned alert is about
    count: int | None = Field(None, exclude_if=lambda v: v is None)  # recent rows behind a limit alert (loops, cost stops, over-limit results)
    # a target_missed alert names its agent version and measure; the other alerts leave them out
    agent: safe(r"[a-z][a-z_]{0,31}") | None = Field(None, exclude_if=lambda v: v is None)
    version: safe(r"v[0-9]{3}") | None = Field(None, exclude_if=lambda v: v is None)
    measure: safe(r"[a-z0-9_]{1,32}") | None = Field(None, exclude_if=lambda v: v is None)


class AlertView(BaseModel):
    alerts: list[Alert]
    truncated: bool
    server_time: Stamp


MODELS = [TeamView, QueueView, AlertView]
check_models(MODELS)


def scoped(ctx, me, members: list[dict]) -> list[dict]:
    """A supervisor sees the agents of their own team (none without a team) unless they also hold admin or superuser.
    Each member is named as the viewer may see them (names.visible), else by the staff id."""
    if authz.team_scoped(me.all_roles):
        mine = ctx.users.team_of(me.id)
        if mine is None:
            return []
        ours = {u.staff_id for u, _st, _at in ctx.users.all() if u.role == "agent" and ctx.users.team_of(u.id) == mine}
        members = [m for m in members if m.get("id") in ours]
    names = visible(ctx, me, [m.get("id") for m in members])
    return [{**m, "name": names.get(m.get("id"), m.get("id"))} for m in members]


def build_router(calls: CallsConfig, targets: TargetAlerts | None = None, worker: WorkerAlerts | None = None) -> APIRouter:
    r = APIRouter(prefix="/api")
    client = calls.client

    async def fetch(request: Request, who: Subject, build) -> dict:
        hub = request.app.state.hub
        if hub.cause or client is None:
            raise await asyncio.to_thread(_down, request, who, None, hub.cause or "missing", ACTION)
        try:
            with _trace(request):
                raw = await client.monitor()
            return build(raw, request.app.state.ctx, who.user).model_dump()
        except (CallStateDown, ValidationError, TypeError, KeyError, AttributeError) as e:
            log.warning(json.dumps({"event": "monitor_upstream_failed", "error_type": type(e).__name__}))
            raise await asyncio.to_thread(_down, request, who, None, _cause(e), ACTION) from None

    @r.get("/team/presence", response_model=TeamView)
    async def team(request: Request, who: Subject = Depends(require(ACTION))):
        return await fetch(request, who, lambda raw, ctx, me: TeamView.model_validate({
            "server_time": raw["server_time"], "members": scoped(ctx, me, raw["members"]), "queues": raw["queues"],
            "metrics": raw.get("metrics") or {}}))

    @r.get("/queue/overview", response_model=QueueView)
    async def queue(request: Request, who: Subject = Depends(require(ACTION))):
        return await fetch(request, who, lambda raw, ctx, me: QueueView.model_validate({
            "waiting": raw["waiting"], "agents": scoped(ctx, me, raw["members"]), "server_time": raw["server_time"],
            "abandoned": raw.get("abandoned") or [], "unstaffed": raw.get("unstaffed") or {}}))

    @r.get("/alerts", response_model=AlertView)
    async def alerts(request: Request, who: Subject = Depends(require(ACTION))):
        extra = [*(await targets.alerts() if targets is not None else []), *(await worker.alerts() if worker is not None else [])]
        return await fetch(request, who, lambda raw, ctx, me: AlertView.model_validate({
            "alerts": [*extra, *raw["alerts"]], "truncated": raw["truncated"], "server_time": raw["server_time"]}))

    return r
