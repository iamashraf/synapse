"""The agent desk: /api/agent/* proxies call-state's /staff escalation routes for the signed-in agent.

The staff token proves the gateway; X-Staff-User is the session's user name, never anything the browser sent.
Presence, accept, decline, say, end, restore (mine) and wrap-up are audited (an attempt row before call-state is asked, so an audit outage
blocks the change, then the outcome). Accept's LiveKit token goes to the caller untouched and is never logged.
"""
import json
import logging
import re
import unicodedata
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

from synapse.interventions import COACH_NOTES

from . import masking
from .auth import Subject, audit, require
from .calls_api import CallsConfig, _cause, _down as _calls_down
from .callstate_client import CallStateDown, Refused
from .errors import ApiError

log = logging.getLogger("synapse.console")
EID = re.compile(r"[0-9a-f]{12}")  # call-state's escalation id: secrets.token_hex(6)
ACTION = "desk.handle"
CALL_ID = re.compile(r"[0-9a-f]{32}")


class Presence(BaseModel):  # the same fields and limits as call-state's
    model_config = ConfigDict(extra="forbid")
    state: str = Field(max_length=16)
    reason: str | None = Field(None, max_length=16)
    display_name: str | None = Field(None, max_length=64)
    team: str | None = Field(None, max_length=32)
    skills: list[str] | None = Field(None, max_length=8)


class Wrapup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    disposition: Literal["resolved", "callback_needed", "transferred", "no_answer"]


class Monitor(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["listen", "whisper"]


class Say(BaseModel):  # the same cap as call-state's; the text is spoken to a caller, so no control or invisible characters
    model_config = ConfigDict(extra="forbid")
    text: str = Field(max_length=1000)

    @field_validator("text")
    @classmethod
    def clean(cls, v: str) -> str:
        v = "".join(c for c in v if unicodedata.category(c) not in ("Cc", "Cf")).strip()
        if not v:
            raise ValueError("empty")  # the 422 body names the field and kind only, never the input
        return v


def _down(*a) -> ApiError:
    e = _calls_down(*a)  # calls_api's wording is about live calls
    if e.code == "not_configured":
        e.message = "The agent desk is not configured on this server; check the staff token setting."
    elif e.code == "dependency_down":
        e.message = "The agent desk is not available right now."
    return e


RID = re.compile(r"[0-9a-f]{16}")  # call-state's review id: secrets.token_hex(8)


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: StrictInt = Field(ge=1)  # the version read: a claim on a changed review is refused


class Decide(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outcome: Literal["approve", "reject", "edit"]
    version: StrictInt = Field(ge=1)
    card: str | None = Field(None, pattern=r"^card-[0-9]{1,2}$")  # edit only: one of the caller's own card handles


class Coach(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: Literal[tuple(COACH_NOTES)]  # type: ignore[valid-type]  the fixed list; no free text reaches the model


class RoutingMode(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: StrictInt = Field(ge=0, le=2)  # 0 today's pick, 1 rules, 2 scored
    version: StrictInt = Field(ge=0)  # the version read with the mode


def build_router(calls: CallsConfig) -> APIRouter:
    r = APIRouter(prefix="/api/agent")
    client = calls.client

    async def proxy(request: Request, who: Subject, method: str, path: str, body: dict | None = None,
                    audited: str | None = None, role: str | None = None, call_id: str | None = None) -> dict:
        if audited:
            audit(request.app.state.ctx, who.user.id, audited, request.url.path, "attempt", "ok", call_id=call_id)
        if client is None:
            raise _down(request, who, call_id, "missing", audited or ACTION)
        try:
            out = await client.desk(method, path, who.user.name, body, role)
        except Refused as e:
            log.info(json.dumps({"event": "desk_refused", "code": e.code, "upstream_ref": e.ref}))  # call-state's ref, for its log
            if audited:
                _outcome(request, who, audited, "refused", "denied", call_id)
            raise ApiError(e.status, e.code, e.message) from None
        except CallStateDown as e:
            log.warning(json.dumps({"event": "desk_upstream_failed", "error_type": type(e).__name__}))
            raise _down(request, who, call_id, _cause(e), audited or ACTION) from None
        if audited:
            _outcome(request, who, audited, "success", "ok", call_id)
        return out

    def eid_of(eid: str) -> str:
        if not EID.fullmatch(eid):
            raise ApiError(404, "not_found", "Nothing was found here.")
        return eid

    @r.put("/presence")
    async def presence(body: Presence, request: Request, who: Subject = Depends(require(ACTION))):
        return await proxy(request, who, "PUT", "/staff/presence", body.model_dump(exclude_unset=True), "agent.presence")

    @r.post("/heartbeat")
    async def heartbeat(request: Request, who: Subject = Depends(require(ACTION))):
        return await proxy(request, who, "POST", "/staff/heartbeat")  # not audited, as in call-state: one row every few seconds

    @r.get("/escalations/offers")
    async def offers(request: Request, who: Subject = Depends(require(ACTION))):
        out = await proxy(request, who, "GET", "/staff/escalations/offers")
        try:
            return {"offers": [{**o, "summary": masking.mask_text(str(o.get("summary", "")))} for o in out["offers"]]}
        except (KeyError, TypeError, AttributeError):
            raise _down(request, who, None, "down", ACTION) from None

    @r.get("/escalations/mine")
    async def mine(request: Request, who: Subject = Depends(require(ACTION))):
        # the session user's own open escalation (call-state keys it on X-Staff-User), with a fresh LiveKit token: audited, never logged
        return await proxy(request, who, "GET", "/staff/escalations/mine", audited="agent.restore")

    @r.post("/escalations/{eid}/accept")
    async def accept(eid: str, request: Request, who: Subject = Depends(require(ACTION))):
        return await proxy(request, who, "POST", f"/staff/escalations/{eid_of(eid)}/accept", audited="agent.accept")

    @r.post("/escalations/{eid}/decline")
    async def decline(eid: str, request: Request, who: Subject = Depends(require(ACTION))):
        return await proxy(request, who, "POST", f"/staff/escalations/{eid_of(eid)}/decline", audited="agent.decline")

    @r.post("/escalations/{eid}/say")
    async def say(eid: str, body: Say, request: Request, who: Subject = Depends(require(ACTION))):
        # ownership is call-state's check (a person who is not the owner gets its 409 conflict); the audit row has no text field
        return await proxy(request, who, "POST", f"/staff/escalations/{eid_of(eid)}/say", body.model_dump(), "agent.say")

    @r.post("/escalations/{eid}/end")
    async def end(eid: str, request: Request, who: Subject = Depends(require(ACTION))):
        # hand the call back to the AI and move the agent to wrap-up; only the owner's live escalation (call-state's check)
        return await proxy(request, who, "POST", f"/staff/escalations/{eid_of(eid)}/hand_back", audited="agent.end")

    @r.post("/wrapup")
    async def wrapup(body: Wrapup, request: Request, who: Subject = Depends(require(ACTION))):
        return await proxy(request, who, "POST", "/staff/wrapup", body.model_dump(), "agent.wrapup")

    # supervisor listen-in and whisper: the console authorises calls.monitor and vouches the role; call-state decides and mints the tokens
    def call_of(call_id: str) -> str:
        if not CALL_ID.fullmatch(call_id):
            raise ApiError(404, "not_found", "Nothing was found here.")
        return call_id

    def supervisor(who: Subject) -> str:
        return "supervisor" if "supervisor" in who.user.all_roles else ""  # fail closed: call-state refuses anything else

    mon = APIRouter()  # full paths, beside the /api/agent ones

    @mon.post("/api/calls/{call_id}/monitor")
    async def monitor_start(call_id: str, body: Monitor, request: Request, who: Subject = Depends(require("calls.monitor"))):
        # the answer carries LiveKit tokens: they go to the supervisor untouched and are never logged; the audit rows hold the call id and mode only
        return await proxy(request, who, "POST", f"/staff/calls/{call_of(call_id)}/monitor", body.model_dump(), f"monitor.start.{body.mode}", supervisor(who), call_id=call_of(call_id))

    @mon.post("/api/calls/{call_id}/monitor/renew")
    async def monitor_renew(call_id: str, request: Request, who: Subject = Depends(require("calls.monitor"))):
        # the lease: only a session that still holds calls.monitor can renew, so a removed role lapses within the lease; not audited (periodic)
        return await proxy(request, who, "POST", f"/staff/calls/{call_of(call_id)}/monitor/renew", None, None, supervisor(who))

    @mon.delete("/api/calls/{call_id}/monitor")
    async def monitor_stop(call_id: str, request: Request, who: Subject = Depends(require("calls.monitor"))):
        return await proxy(request, who, "DELETE", f"/staff/calls/{call_of(call_id)}/monitor", None, "monitor.stop", supervisor(who), call_id=call_of(call_id))

    @r.get("/aside")
    async def aside(request: Request, who: Subject = Depends(require(ACTION))):
        return await proxy(request, who, "GET", "/staff/escalations/aside")  # polled while on a call: not audited, like the heartbeat

    routing = APIRouter(prefix="/api/routing")  # the routing mode setting for admins and supervisors, through the same proxy

    @routing.get("/mode")
    async def routing_read(request: Request, who: Subject = Depends(require("routing.mode"))):
        return await proxy(request, who, "GET", "/staff/routing/mode")

    @routing.put("/mode")
    async def routing_save(body: RoutingMode, request: Request, who: Subject = Depends(require("routing.mode"))):
        return await proxy(request, who, "PUT", "/staff/routing/mode", body.model_dump(), "routing.mode")

    # staff review of a pending action (HITL): the console authorises approvals.decide and vouches the role; call-state's rule
    # narrows it per tool (its approvers), runs the claim's compare-and-set and the decision. Bodies are closed codes and handles.
    def approver(who: Subject) -> str:
        roles = who.user.all_roles
        return "supervisor" if "supervisor" in roles else "agent" if "agent" in roles else ""  # fail closed: call-state refuses ""

    def rid_of(rid: str) -> str:
        if not RID.fullmatch(rid):
            raise ApiError(404, "not_found", "Nothing was found here.")
        return rid

    appr = APIRouter()

    @appr.get("/api/approvals")
    async def approvals(request: Request, who: Subject = Depends(require("approvals.decide"))):
        return await proxy(request, who, "GET", "/staff/approvals", None, None, approver(who))  # polled by the desk: not audited

    @appr.post("/api/approvals/{rid}/claim")
    async def approval_claim(rid: str, body: Claim, request: Request, who: Subject = Depends(require("approvals.decide"))):
        return await proxy(request, who, "POST", f"/staff/approvals/{rid_of(rid)}/claim", body.model_dump(), "approval.claim", approver(who))

    @appr.post("/api/approvals/{rid}/decide")
    async def approval_decide(rid: str, body: Decide, request: Request, who: Subject = Depends(require("approvals.decide"))):
        return await proxy(request, who, "POST", f"/staff/approvals/{rid_of(rid)}/decide", body.model_dump(exclude_none=True),
                           f"approval.{body.outcome}", approver(who))

    @appr.post("/api/calls/{call_id}/coach")
    async def coach(call_id: str, body: Coach, request: Request, who: Subject = Depends(require("calls.coach"))):
        # a fixed code from the closed list; its note reaches the assistant's next turn, never the caller, never free text
        return await proxy(request, who, "POST", f"/staff/calls/{call_of(call_id)}/coach", body.model_dump(), "call.coach",
                           supervisor(who), call_id=call_of(call_id))

    r.routes.extend(mon.routes)
    r.routes.extend(routing.routes)  # full paths: they sit beside the /api/agent ones
    r.routes.extend(appr.routes)
    return r


def _outcome(request: Request, who: Subject, action: str, outcome: str, reason: str, call_id: str | None = None) -> None:
    """The outcome row after call-state acted: best effort, since failing now would lose an accept's token, not undo it."""
    try:
        request.app.state.ctx.audit.write(who.user.id, action, request.url.path, outcome, call_id=call_id, reason=reason)
    except Exception as e:
        log.error(json.dumps({"event": "audit_unavailable", "error_type": type(e).__name__}))
