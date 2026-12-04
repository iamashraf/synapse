"""The agent desk: /api/agent/* proxies call-state's /staff escalation routes for the signed-in agent.

The staff token proves the gateway; X-Staff-User is the session's user name, never anything the browser sent.
Presence, accept, decline, say, end (hand back), end call, restore (mine), leaving, wrap-up and transfer are audited (an attempt row before call-state is asked, so an audit outage
blocks the change, then the outcome). Accept's LiveKit token goes to the caller untouched and is never logged.
"""
import hashlib
import json
import logging
import re
import time
import unicodedata
from collections import OrderedDict
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, ValidationError, field_validator

from synapse.interventions import COACH_NOTES, HANDBACK_DISPOSITIONS, HANDBACK_MOODS, HANDBACK_TOPICS

from . import masking
from .auth import Subject, audit, require
from .calls_api import SEEN_MAX, CallsConfig, Name, Stamp, _cause, _down as _calls_down
from .callstate_client import OWN_REFUSALS, REFUSALS, CallStateDown, Refused
from .errors import ApiError
from .throttle import RateLimit

log = logging.getLogger("synapse.console")
EID = re.compile(r"[0-9a-f]{12}")  # call-state's escalation id: secrets.token_hex(6)
ACTION = "desk.handle"
CALL_ID = re.compile(r"[0-9a-f]{32}")
QID = r"^[a-z0-9_-]{1,32}$"  # call-state's queue id shape
TRANSFER = "agent.transfer"
UNKNOWN = "The transfer result is not known. Trying again is safe: it never moves the call twice."
SENT = {"ReadTimeout", "ReadError", "RemoteProtocolError", "json", "shape"}  # CallStateDown causes after the request went out
NOT_NOW = "This call cannot be transferred right now."  # the transfer routes' words for any other refusal: call-state's never travel on


class Presence(BaseModel):  # the same fields and limits as call-state's
    model_config = ConfigDict(extra="forbid")
    state: str = Field(max_length=16)
    reason: str | None = Field(None, max_length=16)
    display_name: str | None = Field(None, max_length=64)
    team: str | None = Field(None, max_length=32)
    skills: list[str] | None = Field(None, max_length=8)


class HeartbeatOut(BaseModel):  # the web reads the presence from this reply; anything else upstream adds is dropped
    ok: bool
    presence: Literal["ready", "not_ready", "offline", "reserved", "on_call", "wrap_up"] | None
    reason: str | None


class Page(BaseModel):  # the desk page's id (call-state's shape); optional: a page built before it sends no body
    model_config = ConfigDict(extra="forbid")
    page: str | None = Field(None, pattern=r"^[0-9a-f]{32}$")


class Wrapup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    disposition: Literal["resolved", "callback_needed", "transferred", "no_answer"]


class Monitor(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["listen", "whisper"]


class Say(BaseModel):  # the same cap as call-state's; the text is shown to the chat customer as a person line (never spoken), so no control or invisible characters
    model_config = ConfigDict(extra="forbid")
    text: str = Field(max_length=1000)

    @field_validator("text")
    @classmethod
    def clean(cls, v: str) -> str:
        v = "".join(c for c in v if unicodedata.category(c) not in ("Cc", "Cf")).strip()
        if not v:
            raise ValueError("empty")  # the 422 body names the field and kind only, never the input
        return v


class TransferIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    qid: str = Field(pattern=QID)


class TransferOut(BaseModel):
    """call-state's answer: `queued` with the NEW eid (the target queue's row, never the desk's own call), or `transferred` with the
    old eid when a retry finds the new row has ended since. Either way the call moved."""
    eid: str = Field(pattern=r"^[0-9a-f]{12}$")
    state: Literal["queued", "transferred"]
    qid: str = Field(pattern=QID)
    name: str | None = Field(None, max_length=64)  # None when the queue was removed since


class Target(BaseModel):
    qid: str = Field(pattern=QID)
    name: str = Field(max_length=64)
    open: StrictBool
    staffed: StrictBool


class Targets(BaseModel):
    queues: list[Target] = Field(max_length=20)


class HandledItem(BaseModel):
    """One row of My calls, as call-state's /staff/escalations/handled sends it: no eid, customer, reason or summary text.
    A field call-state adds is dropped here, never passed on."""
    call: masking.safe(r"[0-9a-f]{4}")  # the call id's last 4
    channel: Literal["voice", "chat"]
    line: Name = None
    at: Stamp = None
    seconds: StrictInt | None = Field(None, ge=0, le=2 ** 31 - 1)
    state: Literal["live", "ended"]
    disposition: Literal["resolved", "callback_needed", "transferred", "no_answer"] | None = None
    taken_over: StrictBool
    not_connected: StrictBool
    summary: StrictBool
    transferred_to: masking.safe(r"[A-Za-z0-9][A-Za-z0-9 _.:&'-]{0,63}", lenient=True, mask=True) = None  # a queue name: staff text with spaces


class HandledPage(BaseModel):
    items: list[HandledItem] = Field(max_length=20)
    total: StrictInt = Field(ge=0)
    offset: StrictInt = Field(ge=0)
    limit: StrictInt = Field(ge=1, le=20)


class HistoryLine(BaseModel):
    """One chat line a desk is handed at accept, restore and take-over, in the desk's words: the transcript's who (caller,
    agent, person). call-state sends its chat stream's words, where the assistant is `assistant`."""
    seq: StrictInt = Field(ge=0)
    role: Literal["caller", "agent", "person"]
    text: masking.Masked
    ts: masking.safe(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z")

    @field_validator("role", mode="before")
    @classmethod
    def desk_word(cls, v):
        return "agent" if v == "assistant" else v


masking.check_models([HandledPage, HistoryLine])


def desk_history(out):
    """The handoff with its chat history in the desk's words; a body without one passes unchanged. call-state has already
    acted, so an unreadable line is dropped and counted in history_dropped (the desk says lines are missing), never a 503."""
    if not isinstance(out, dict) or "history" not in out:
        return out
    lines, bad = [], 0
    for line in out["history"] if isinstance(out["history"], list) else []:
        try:
            lines.append(HistoryLine.model_validate(line).model_dump())
        except ValidationError:
            bad += 1
    if bad:
        log.warning(json.dumps({"event": "desk_history_lines_dropped", "count": bad}))  # a count only: never the line
    dropped = out.get("history_dropped")
    return {**out, "history": lines, "history_dropped": (dropped if type(dropped) is int and dropped >= 0 else 0) + bad}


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


class HandBack(BaseModel):  # call-state's closed hand-back summary: codes only, nothing typed reaches the assistant
    model_config = ConfigDict(extra="forbid", strict=True)
    disposition: Literal[HANDBACK_DISPOSITIONS]  # type: ignore[valid-type]
    done: list[Literal[tuple(HANDBACK_TOPICS)]] = Field(default_factory=list, max_length=len(HANDBACK_TOPICS))  # type: ignore[valid-type]
    todo: list[Literal[tuple(HANDBACK_TOPICS)]] = Field(default_factory=list, max_length=len(HANDBACK_TOPICS))  # type: ignore[valid-type]
    mood: Literal[tuple(HANDBACK_MOODS)]  # type: ignore[valid-type]
    identity_checked: StrictBool


class Correct(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: Literal["card"]  # the one captured field a person may correct today: the pending action's card
    value: str = Field(pattern=r"^card-[0-9]{1,2}$")
    current: str = Field(pattern=r"^card-[0-9]{1,2}$")  # the card the person saw: a changed one is refused


class RoutingMode(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: StrictInt = Field(ge=0, le=2)  # 0 today's pick, 1 rules, 2 scored
    version: StrictInt = Field(ge=0)  # the version read with the mode


def build_router(calls: CallsConfig) -> APIRouter:
    r = APIRouter(prefix="/api/agent")
    client = calls.client

    async def proxy(request: Request, who: Subject, method: str, path: str, body: dict | None = None,
                    audited: str | None = None, role: str | None = None, call_id: str | None = None, action: str = ACTION) -> dict:
        if audited:
            audit(request.app.state.ctx, who.user.id, audited, request.url.path, "attempt", "ok", call_id=call_id, role=who.user.role)
        if client is None:
            raise _down(request, who, call_id, "missing", audited or action)
        try:
            out = await client.desk(method, path, who.user.name, body, who.user.role if role is None else role, who.user.staff_id)
        except Refused as e:
            log.info(json.dumps({"event": "desk_refused", "code": e.code, "upstream_ref": e.ref}))  # call-state's ref, for its log
            if audited:
                _outcome(request, who, audited, "refused", "denied", call_id)
            raise ApiError(e.status, e.code, e.message) from None
        except CallStateDown as e:
            log.warning(json.dumps({"event": "desk_upstream_failed", "error_type": type(e).__name__}))
            raise _down(request, who, call_id, _cause(e), audited or action) from None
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

    # Beats and leavings have their own per-session limits, off the shared 30: every console tab beats every 15 s.
    # 40 = 8 tabs x 4 beats a minute + 8 for the at-once beats of reloads and closes; 10 leavings = 8 tabs closing at once + 2
    tabs = "Too many console tabs are open for this sign-in. Close some and try again."
    beats, leavings = (RateLimit(time.time, limit=40), tabs), (RateLimit(time.time, limit=10), tabs)

    @r.post("/heartbeat", response_model=HeartbeatOut)
    async def heartbeat(request: Request, body: Page | None = None, who: Subject = Depends(require(ACTION, beats))):
        return await proxy(request, who, "POST", "/staff/heartbeat", body.model_dump() if body else None)  # not audited, as in call-state: one row every few seconds

    @r.post("/leaving")
    async def leaving(request: Request, body: Page | None = None, who: Subject = Depends(require(ACTION, leavings))):
        # the desk page's pagehide: once per close, so audited here (call-state does not audit it, like the heartbeat)
        await proxy(request, who, "POST", "/staff/leaving", body.model_dump() if body else None, audited="agent.leaving")
        return {"ok": True}

    @r.get("/escalations/offers")
    async def offers(request: Request, who: Subject = Depends(require(ACTION))):
        out = await proxy(request, who, "GET", "/staff/escalations/offers")
        try:
            return {"offers": [{**o, "summary": masking.mask_text(str(o.get("summary", ""))),
                                 "verification": masking.mask_text(str(o.get("verification", ""))),
                                 **({"transferred_from": masking.mask_text(str(v))} if (v := o.get("transferred_from")) else {})}
                                for o in out["offers"]]}
        except (KeyError, TypeError, AttributeError):
            raise _down(request, who, None, "down", ACTION) from None

    @r.get("/escalations/mine")
    async def mine(request: Request, who: Subject = Depends(require(ACTION))):
        # the session user's own open escalation (call-state keys it on X-Staff-User), with a fresh LiveKit token: audited, never logged
        out = await proxy(request, who, "GET", "/staff/escalations/mine", audited="agent.restore")
        return {**out, "open": desk_history(out["open"])} if isinstance(out, dict) and isinstance(out.get("open"), dict) else out

    @r.post("/escalations/{eid}/accept")
    async def accept(eid: str, request: Request, who: Subject = Depends(require(ACTION))):
        return desk_history(await proxy(request, who, "POST", f"/staff/escalations/{eid_of(eid)}/accept", audited="agent.accept"))

    @r.post("/escalations/{eid}/decline")
    async def decline(eid: str, request: Request, who: Subject = Depends(require(ACTION))):
        return await proxy(request, who, "POST", f"/staff/escalations/{eid_of(eid)}/decline", audited="agent.decline")

    @r.post("/escalations/{eid}/say")
    async def say(eid: str, body: Say, request: Request, who: Subject = Depends(require(ACTION))):
        # ownership is call-state's check (a person who is not the owner gets its 409 conflict); the audit row has no text field
        return await proxy(request, who, "POST", f"/staff/escalations/{eid_of(eid)}/say", body.model_dump(), "agent.say")

    @r.post("/escalations/{eid}/end")
    async def end(eid: str, request: Request, body: HandBack | None = None, who: Subject = Depends(require(ACTION))):
        # hand the call back to the AI and move the agent to wrap-up; only the owner's live escalation (call-state's check).
        # With a body: the closed summary the assistant reads next and the disposition, saved with the hand-back
        return await proxy(request, who, "POST", f"/staff/escalations/{eid_of(eid)}/hand_back", body.model_dump() if body else None,
                           audited="agent.end")

    @r.post("/escalations/{eid}/end-call")
    async def end_call(eid: str, request: Request, who: Subject = Depends(require(ACTION))):
        # end the call for the caller; only the owner's live escalation (call-state's check). The agent moves to wrap-up
        return await proxy(request, who, "POST", f"/staff/escalations/{eid_of(eid)}/end_call", audited="agent.end_call")

    @r.get("/escalations/{eid}/transfer-targets", response_model=Targets)
    async def transfer_targets(eid: str, request: Request, who: Subject = Depends(require("desk.transfer"))):
        try:
            out = await proxy(request, who, "GET", f"/staff/escalations/{eid_of(eid)}/transfer_targets", action="desk.transfer")  # a read: not audited
        except ApiError as x:
            if x.code in REFUSALS:  # a call-state refusal, not the console's own 404 or 503
                x.message = NOT_NOW
            raise
        try:
            return Targets.model_validate(out)
        except ValidationError:
            raise _down(request, who, None, "down", "desk.transfer") from None

    transfers = RateLimit(time.time, limit=5)  # per session: below call-state's 10 and the app's 30, so the desk sees this message

    @r.post("/escalations/{eid}/transfer", response_model=TransferOut)
    async def transfer(eid: str, body: TransferIn, request: Request, who: Subject = Depends(require("desk.transfer"))):
        ctx, res = request.app.state.ctx, f"esc:{eid_of(eid)}"  # the audit rows name the escalation, never the queue
        if client is None:
            raise _down(request, who, None, "missing", TRANSFER, res)
        if not transfers.allow(who.sid):
            audit(ctx, who.user.id, TRANSFER, res, "denied", "rate_limit", role=who.user.role)
            raise ApiError(429, "transfer_rate_limited", "Too many transfers. Try again in a minute.", headers={"Retry-After": "60"})
        audit(ctx, who.user.id, TRANSFER, res, "attempt", "ok", role=who.user.role)
        try:
            raw = await client.desk("POST", f"/staff/escalations/{eid}/transfer", who.user.name, body.model_dump(), who.user.role, who.user.staff_id)
            out = TransferOut.model_validate(raw)
        except Refused as e:
            log.info(json.dumps({"event": "desk_refused", "code": e.code, "upstream_ref": e.ref}))
            _outcome(request, who, TRANSFER, "refused", "denied", resource=res)
            raise ApiError(e.status, e.code, e.message if e.code in OWN_REFUSALS else NOT_NOW,
                           headers={"Retry-After": "60"} if e.status == 429 else None) from None
        except (CallStateDown, ValidationError) as e:
            log.warning(json.dumps({"event": "desk_upstream_failed", "error_type": type(e).__name__}))
            if isinstance(e, ValidationError) or str(e) in SENT:  # call-state may have moved the call
                _outcome(request, who, TRANSFER, "failure", "outcome unknown", resource=res)
                raise ApiError(503, "outcome_unknown", UNKNOWN) from None
            raise _down(request, who, None, _cause(e), TRANSFER, res) from None
        _outcome(request, who, TRANSFER, "success", "transferred", resource=res)
        return out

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

    @mon.post("/api/calls/{call_id}/take-over")
    async def take_over(call_id: str, request: Request, who: Subject = Depends(require("calls.take_over"))):
        # the taker's name and team come from the console's own records, never the browser; the answer is accept's handoff
        if not CALL_ID.fullmatch(call_id):  # call-state's answer for an unknown call: malformed and unknown look the same (ADR 0098)
            raise ApiError(409, "take_over_refused", "This call cannot be taken over.")
        team = request.app.state.ctx.users.team_of(who.user.id)
        body = {"display_name": who.user.name[:64], "team": team[1][:32] if team else None}
        return desk_history(await proxy(request, who, "POST", f"/staff/calls/{call_of(call_id)}/take_over", body, "calls.take_over", supervisor(who), call_id=call_of(call_id)))

    @mon.post("/api/calls/{call_id}/monitor/renew")
    async def monitor_renew(call_id: str, request: Request, who: Subject = Depends(require("calls.monitor"))):
        # the lease: only a session that still holds calls.monitor can renew, so a removed role lapses within the lease; not audited (periodic)
        return await proxy(request, who, "POST", f"/staff/calls/{call_of(call_id)}/monitor/renew", None, None, supervisor(who))

    @mon.delete("/api/calls/{call_id}/monitor")
    async def monitor_stop(call_id: str, request: Request, who: Subject = Depends(require("calls.monitor"))):
        return await proxy(request, who, "DELETE", f"/staff/calls/{call_of(call_id)}/monitor", None, "monitor.stop", supervisor(who), call_id=call_of(call_id))

    calls_reads = RateLimit(time.time, limit=20)  # per session: paging a few times a minute; a GET skips the shared write limit
    # shortcut: first views live in this process only (a restart audits a view again, the safe direction), as calls_api's
    calls_seen: OrderedDict[str, None] = OrderedDict()

    @r.get("/calls", response_model=HandledPage)
    async def my_calls(request: Request, offset: int = Query(0, ge=0, le=10_000), who: Subject = Depends(require(ACTION))):
        """My calls: the session user's own handled calls, newest first. call-state keys them on the vouched user name only;
        nothing the browser sends names a person. The first view in a console session writes one audit row (ADR 0094)."""
        ctx, action = request.app.state.ctx, "agent.calls_read"
        if not calls_reads.allow(who.sid):
            audit(ctx, who.user.id, action, request.url.path, "denied", "rate_limit")
            raise ApiError(429, "rate_limited", "Too many requests. Try again in a minute.", headers={"Retry-After": "60"})
        out = await proxy(request, who, "GET", f"/staff/escalations/handled?offset={offset}", action=action)
        try:
            page = HandledPage.model_validate(out).model_dump()
        except ValidationError:
            raise _down(request, who, None, "down", action) from None
        key = hashlib.sha256(who.sid.encode()).hexdigest()  # the session's hash, never in the row
        if key not in calls_seen:
            audit(ctx, who.user.id, action, request.url.path, "success", "ok")  # a failed write is a 503: nothing is returned
            calls_seen[key] = None
            if len(calls_seen) > SEEN_MAX:
                calls_seen.popitem(last=False)
        return page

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
        return ",".join(r for r in ("agent", "supervisor") if r in roles)  # every approver role held (call-state matches any); "" fails closed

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

    # a person corrects a captured field of the assistant's pending action (HITL phase 4): call-state validates it as the AI's
    # request is validated and the caller hears the new detail read back before anything runs
    @appr.get("/api/calls/{call_id}/correction")
    async def correction(call_id: str, request: Request, who: Subject = Depends(require("calls.correct"))):
        return await proxy(request, who, "GET", f"/staff/calls/{call_of(call_id)}/correction", None, None, approver(who))  # polled: not audited

    @appr.post("/api/calls/{call_id}/correct")
    async def correct(call_id: str, body: Correct, request: Request, who: Subject = Depends(require("calls.correct"))):
        return await proxy(request, who, "POST", f"/staff/calls/{call_of(call_id)}/correct", body.model_dump(), "call.correct",
                           approver(who), call_id=call_of(call_id))

    r.routes.extend(mon.routes)
    r.routes.extend(routing.routes)  # full paths: they sit beside the /api/agent ones
    r.routes.extend(appr.routes)
    return r


def _outcome(request: Request, who: Subject, action: str, outcome: str, reason: str, call_id: str | None = None,
             resource: str | None = None) -> None:
    """The outcome row after call-state acted: best effort, since failing now would lose an accept's token, not undo it."""
    try:
        request.app.state.ctx.audit.write(who.user.id, action, resource or request.url.path, outcome, call_id=call_id, reason=reason, **({"role": who.user.role} if who.user.role else {}))
    except Exception as e:
        log.error(json.dumps({"event": "audit_unavailable", "error_type": type(e).__name__}))
