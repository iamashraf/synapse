"""Staff routes for a human agent: presence, offers, accept, decline, wrap-up. Mounted only when
ESCALATION_HUMANS=1. X-Staff-Token proves the gateway; X-Staff-Id is the staff id of the signed-in console user the gateway vouches for."""
import asyncio
import logging
import os
import re
import secrets
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from synapse.versioned import iso_z
from synapse.ids import HEX32 as CALL_ID, STAFF_ID
from synapse.audit.row import AuditEvent, SubjectRef, scan
from synapse.callstate import flowstate, graphexec, hitl, staff_monitor
from synapse.callstate.chat_routes import _ROLE
from synapse.callstate.transcript import kept_numbers, mask
from synapse.callstate.transcript_routes import Window
from synapse.callstate.ctx import Ctx
from synapse.callstate.staff_auth import staff_auth
from synapse.envcfg import env_setting
from synapse.escalation import presence as pres
from synapse.escalation.engine import EscalationEngine, EscalationRefused
from synapse.escalation.settings import RoutingError
from synapse.escalation.model import DISPOSITIONS, OPEN_STATES, MediaUnavailable, Reason, Trigger
from synapse.escalation.store import EscalationStore, EscalationUnavailable
from synapse.flow.machine import Refused as FlowRefused
from synapse.guard import mask_display
from synapse.interventions import HandBack, Page, Presence, RoutingMode, RoutingSave
from synapse.knowledge.escalation import KnowledgeAttachment
from synapse.callstate.staff_listen import WATCH, Denied, Monitors
from synapse.livekit_grants import AGENT_PREFIX, agent_aside_token, agent_token

log = logging.getLogger(__name__)
NAME = re.compile(r"[a-z0-9._-]{1,64}")  # the audit row's Name shape
ROLE = re.compile(r"[a-z_]{1,32}")
HISTORY_LINES, HISTORY_CHARS = 200, 1000  # what a desk shows of a chat at accept: the newest lines, each cut
HANDLED_PAGE = 20  # rows a page of My calls
ESC_ID = re.compile(r"[0-9a-f]{8,32}")  # the chain row's esc: resource shape
TOKEN_TTL = 60
# code -> (status, fixed message); nothing the caller sent is ever echoed
ERRORS = {
    "bad_request": (400, "The request is not valid."),
    "not_offered_to_you": (403, "This call is not offered to you."),
    "session_expired": (409, "Your session expired. Send a heartbeat and set ready again."),
    "move_not_allowed": (422, "That presence change is not allowed."),
    "invalid_disposition": (422, "The disposition is not one of the allowed values."),
    "not_in_wrap_up": (409, "You are not in wrap-up."),
    "conflict": (409, "The request conflicts with the current state."),
    "media_unavailable": (503, "Call audio is not available."),
    "unavailable": (503, "State is not available."),
    "forbidden": (403, "You cannot monitor calls."),
    "not_monitorable": (409, "This call cannot be monitored."),
    "no_human_agent": (409, "No person is on this call."),
    "monitor_busy": (409, "Two supervisors are already monitoring this call."),
    "rate_limited": (429, "Too many monitor requests. Try again in a minute."),
    "bad_target": (422, "That queue cannot take a transfer."),
    "target_unavailable": (409, "That queue cannot take the call right now."),
    "transfer_limit": (409, "This call cannot be transferred again."),
    "transfer_rate_limited": (429, "Too many transfer requests. Try again in a minute."),
    "take_over_forbidden": (403, "You cannot take over calls."),
    "take_over_refused": (409, "This call cannot be taken over."),  # unknown, no person, not live: one answer, no oracle
    "take_over_busy": (409, "Finish your own call before you take over another."),
    "take_over_rate_limited": (429, "Too many take-over requests. Try again in a minute."),
    "take_over_claimed": (409, "Someone else has just taken this call."),
    "separation_of_duties": (403, "You cannot unlock a customer whose call you handled."),
    "end_forbidden": (403, "You cannot end calls."),
    "end_refused": (409, "This call has already ended or cannot be found."),
    "invalid_routing": (422, "The routing settings are not valid."),
}
REFUSED = {"not_offered_to_user": "not_offered_to_you", "not_in_wrap_up": "not_in_wrap_up", "attachment_too_large": "bad_request",
           "invalid_disposition": "invalid_disposition", "bad_target": "bad_target", "target_unavailable": "target_unavailable",
           "transfer_limit": "transfer_limit"}
# code -> the registered audit reason its terminal row carries
AUDIT_REASON = {"not_offered_to_you": "not offered to you", "session_expired": "expired", "move_not_allowed": "move not allowed",
                "media_unavailable": "state unavailable", "unavailable": "state unavailable",
                "forbidden": "role not allowed", "not_monitorable": "call not monitorable", "no_human_agent": "no human agent",
                "monitor_busy": "monitor limit", "rate_limited": "rate_limit", "transfer_rate_limited": "rate_limit",
                "bad_target": "escalation transfer refused", "target_unavailable": "escalation transfer refused",
                "transfer_limit": "escalation transfer refused", "take_over_forbidden": "role not allowed",
                "take_over_refused": "take-over refused", "take_over_busy": "take-over refused", "take_over_rate_limited": "rate_limit", "take_over_claimed": "take-over claimed",
                "separation_of_duties": "own call unlock refused", "end_forbidden": "role not allowed", "end_refused": "call ended"}


class TakeOverBody(BaseModel):  # the taker's team as the console knows it; never a name, never caller data
    model_config = ConfigDict(extra="forbid")
    team: str | None = Field(None, max_length=32)


TAKE_OVERS_PER_MIN = 5  # per supervisor: each one moves a person off a call


class _Claimed(Exception):
    """Another supervisor took the call inside the claim lease (hitl.take): rolls the take-over's transaction back."""


class MonitorBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: str = Field(max_length=16)




class Refused(HTTPException):
    """A refusal that answers in the escalation routes' fixed error body; `detail` is the ERRORS code, `audit_reason` the
    registered reason the route's terminal audit rows carry."""
    def __init__(self, code: str, audit_reason: str | None = None):
        super().__init__(ERRORS[code][0], code)
        self.audit_reason = audit_reason or AUDIT_REASON.get(code, "invalid request")


def reason_of(e: BaseException) -> str:
    """The registered audit reason for a route's failure: a Refused names its own; a bad body is an invalid request."""
    if isinstance(e, Refused):
        return e.audit_reason
    return "invalid request" if isinstance(e, (RequestValidationError, HTTPException)) else "state unavailable"


@dataclass
class Rec:
    """What a route's terminal audit rows carry: the action, the escalation and call it touched, the reason when it returns."""
    action: str
    eid: str | None = None
    call_id: str | None = None
    ok: str = "ok"
    who: tuple[str, str] | None = None  # (staff id, role) the console vouched for, when the chain row should name them
    queue: str | None = None  # the queue a raise put the call in: Explain names it
    trigger: str | None = None  # the closed trigger a raise came with: Explain names who raised by it
    agent: str | None = None  # the specialist active when a raise came with ai_flag


def _fail(code: str) -> JSONResponse:
    status, message = ERRORS[code]
    return JSONResponse({"error": {"code": code, "message": message, "ref": secrets.token_hex(6)}}, status_code=status)


def start_ticker(eng: EscalationEngine, interval: float = 1.0, alerts: Callable[[], object] | None = None, alerts_every: float = 5.0):
    """Run eng.tick() every interval seconds on a daemon thread; returns stop(). tick takes the engine's lock (call-state's).
    alerts, when given, runs every alerts_every seconds apart from the tick: the service alerts advance and log with nobody watching the wall."""
    stop = threading.Event()
    last_purge = [float("-inf")]
    last_alerts = [float("-inf")]

    def loop():
        sweeper = threading.Thread()
        while not stop.wait(interval):
            if (sweep := getattr(eng, "sweep_monitors", None)) is not None and not sweeper.is_alive():  # before and apart from the tick: a failing tick must not stop removals
                sweeper = threading.Thread(target=sweep, name="monitor-sweep", daemon=True)  # LiveKit calls never hold up the escalation tick
                sweeper.start()
            if alerts is not None and time.monotonic() - last_alerts[0] >= alerts_every:
                last_alerts[0] = time.monotonic()
                try:
                    alerts()
                except Exception as exc:
                    log.error("service alerts pass failed: %s", type(exc).__name__)
            try:
                eng.tick()
                if time.monotonic() - last_purge[0] >= PURGE_EVERY_S:
                    last_purge[0] = time.monotonic()
                    log.info("chat text purge blanked %d directives", eng.purge_text(eng.clock() - CHAT_TEXT_DAYS * 86400))
                    if (rows := getattr(eng, "purge_directive_rows", None)) is not None:
                        log.info("directive purge deleted %d rows", rows(eng.clock() - DIRECTIVE_ROW_DAYS * 86400))
            except Exception as exc:  # the class only: a message could carry a row
                log.error("escalation tick failed: %s", type(exc).__name__)

    t = threading.Thread(target=loop, name="escalation-tick", daemon=True)
    t.start()

    def stop_it():
        stop.set()
        t.join(5)
    return stop_it


class WorkerMedia(BaseModel):
    model_config = ConfigDict(extra="forbid")
    identity: str = Field(max_length=96)
    event: str = Field(pattern=r"^(?:track_published|participant_left)$")


_TIER_LABEL = {"unverified": "not verified", "voice_verified": "verified: voice", "strong_verified": "verified: keypad"}
_WHY = {"asked_for_person": "The caller asked for a person.", "complaint": "The caller has a complaint.",
        "cannot_help": "The assistant could not help the caller.", "cost_limit": "The call reached its spend cap."}


def person_note(call, reason) -> dict:
    """What the desk offer shows when the worker sends no attachment: the call's own tier as a coarse label and one or two
    fixed sentences from structured facts (the closed reason, whether a card was frozen). No caller text, id or number."""
    rec = call["record"]
    froze = any(d.startswith("froze ") for d in rec.done)
    return {"summary": _WHY.get(reason, "The call was passed to a person.") + (" A card was frozen on this call." if froze else ""),
            "verification": _TIER_LABEL.get(rec.tier, "not verified")}


class Escalate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trigger: Trigger  # closed lists: no caller text reaches the store or the console through these
    reason: Reason
    attachment: KnowledgeAttachment | None = None  # typed and extra=forbid: no numeric leaf or free key reaches the store


class Wrapup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    disposition: str = Field(max_length=32)


class Transfer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    qid: str = Field(max_length=64)  # the shape (QID) is checked in the handler: a bad one is 400 bad_request, not the 422 a pattern gives


QID = re.compile(r"[a-z0-9_-]{1,32}")
TRANSFERS_PER_MIN = 10  # per staff user: bounds the transfer attempts that reach the engine; each request still writes its own audit rows


class Say(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=1000)


CHAT_TEXT_DAYS = 30  # chat-channel spec: chat text is kept 30 days
DIRECTIVE_ROW_DAYS = 90  # the rows hold no text after 30 days; they go after 90, each call's newest staying
PURGE_EVERY_S = 86400


class _Sink:
    """Engine events go into call-state's event log inside the engine's transaction (a rollback takes them back)."""
    def __init__(self, store, wall):
        self.store, self.wall = store, wall

    def append(self, call_id, kind, payload):
        at = iso_z(self.wall())
        trace = self.store.trace_of(call_id) if call_id else None  # the call's own trace: the queue's records join its story
        return self.store.add_events([{"call_id": call_id or "-", "trace_id": trace[0] if trace else None, "at": at, "kind": kind,
                                       "data": payload}])[0]

    def publish(self):
        pass

    def discard(self):
        pass


class _Media:
    """The Hooks seam: accept mints the agent's LiveKit token (identity agent-human-<user>, room call-<id>, 60 s)."""
    def __init__(self, key, secret):
        self.key, self.secret, self.tokens = key, secret, {}

    def mint_token(self, call_id, user):
        try:
            self.tokens[(call_id, user)] = agent_token(self.key, self.secret, call_id, user, TOKEN_TTL)
        except ValueError:
            raise MediaUnavailable("cannot mint") from None

    def revoke_token(self, call_id, user):
        self.tokens.pop((call_id, user), None)

    def on_live(self, call_id, user):
        pass

    def on_returned(self, call_id, outcome):
        pass


CONSENT = ("caller_request", "flow_step")  # the caller's yes (request_human), or no answer to the offer twice (the worker's flow_step)


def over_limit_offer(part: dict | None) -> bool:
    """An offer of a person made for a tool result over its limit is open and the step has the over_limit edge: a
    consenting escalation takes that edge."""
    o = flowstate.offer(part)
    return o is not None and o.get("over_limit", True) and flowstate.OVER_LIMIT in flowstate.step_of(part).on


def enter_escalate_step(ctx, call_id: str, consent: bool = False) -> None:
    """Queued for a person: the flow moves to its escalate step (the one path for a request and a guard flag). `consent`
    after an offer of a person (a tool result over its limit) takes the step's over_limit edge; else its handoff_human edge."""
    with ctx.mutate(call_id) as c:
        if (part := c.get("flow")) is None:
            return
        event = (flowstate.OVER_LIMIT if consent and over_limit_offer(part)
                 else "handoff_human" if "handoff_human" in flowstate.step_of(part).on else None)
        part.pop("offer", None)  # a person is coming, whatever queued them: the offer is spent (a hand-back never asks again)
        if event is None:
            return
        part["resume"] = dict(part["pos"])  # where the agent step comes back to when the escalation is over
        try:
            with graphexec.decided_by("escalation"):  # a graph-engine call's timeline: over_limit too is taken by the escalation here
                flowstate.enter(part, event, ctx.clock(), ctx.wall(), lambda o, r: ctx.audit(c, "flow", o, r))
        except FlowRefused:
            part.pop("resume")  # audited by enter; the escalation stands and the position stays
            return
        if flowstate.step_of(part).type != "escalate":
            part.pop("resume")  # a when route of over_limit chose an agent's step: there is no escalate step to come back from


# what staff read for a call whose keypad missed three times: the class the customer is never told (attachment `keypad_misses`)
_KEYPAD_NOTE = {"id not verified": "Keypad misses: ID not verified", "account locked": "Keypad misses: account locked",
                "id verified": "Keypad misses: ID verified"}


def router(ctx: Ctx, *, store, lock: threading.RLock, write_rows, decider, lk_key: str, lk_secret: str, dispatcher=None,
           taken=None, end_call=None, fence=None, queue_of=lambda call_id, agent: None) -> tuple[APIRouter, EscalationEngine]:
    media = _Media(lk_key, lk_secret)
    # Hold window with nobody signed in. 90 s: past one heartbeat TTL (75 s, a desk that dropped beats back in), past the skill
    # fallback (60 s), leaves a full ring (20 s) of the default queue's 180 s max wait; the machine caps it at the queue's own max wait.
    hold_s = env_setting("ESCALATION_HOLD_S", "90", int, 1, 900)
    eng = EscalationEngine(EscalationStore(store.conn), events=_Sink(store, ctx.wall), hooks=media, clock=lambda: ctx.wall(),
                           lock=lock, fence=fence, queue_of=queue_of, hold_s=hold_s,
                           any_queue=os.environ.get("ESCALATION_ANY_QUEUE") == "1")
    auth = staff_auth(ctx)
    def revoke(room, identity):
        dispatcher.remove_participant(room, identity)  # start refuses when there is none, so this is always there

    def call_ended(call_id):
        try:
            return ctx.fresh(call_id)["state"] == "ended"
        except HTTPException:
            return True

    def recent_calls():
        """Calls whose rooms may still hold a monitor from before a restart: every live call and those that ended within the watch window."""
        now = ctx.wall()
        return [c["id"] for c in ctx.fresh_all() if c["state"] != "ended" or now - (c.get("ended_at") or 0) <= WATCH]

    def lapsed(call_id, reason):
        write_rows([{"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "call_id": call_id, "customer_id": None,
                     "action": "staff.monitor_stop", "outcome": "ok", "reason": reason, "resource": None}])

    monitors = Monitors(lk_key, lk_secret, ctx.wall, revoke=revoke, ended=call_ended, recent=recent_calls, list_room=lambda room: dispatcher.list_participants(room), note=lapsed)
    eng.sweep_monitors = monitors.sweep

    def user_of(x_staff_id: str = Header("")) -> str:
        if STAFF_ID.fullmatch(x_staff_id):
            return x_staff_id  # the one key of a person: a login name, however it is spelt, never matches
        raise Refused("bad_request")

    def staff_of(request):
        """Who the console vouched for on this request: the staff id and the role. Only shapes that fit are kept."""
        h = request.headers
        ident, role = h.get("x-staff-id", ""), h.get("x-staff-role", "")
        return {k: v for k, v, ok in (("staff_id", ident, STAFF_ID.fullmatch(ident)), ("staff_role", role, ROLE.fullmatch(role))) if ok}

    def named(subject, rec):
        """The chain row's subject, with the acting staff member when the route knows them (a Name is lower-case; anything else stays unnamed)."""
        if rec.who and all(NAME.fullmatch(x) for x in rec.who):
            try:  # the chain refuses a digit run or a token-shaped run, and a refused row is lost: such a name stays unnamed
                scan(AuditEvent(kind="outcome", action="staff.monitor_start", decision="ok", rule_id="P4D", reason="monitor started",
                                subject=SubjectRef(user=rec.who[0], role=rec.who[1])))
            except Exception as e:
                log.info("staff name left off an audit row: %s", type(e).__name__)
                return subject
            return replace(subject, user=rec.who[0], role=rec.who[1])
        return subject

    def resource(eid):
        return f"esc:{eid}" if eid and ESC_ID.fullmatch(eid) else None  # a path eid is the caller's text: only an id shape is kept

    def audit(request, action, outcome, reason, eid=None, call_id=None, queue=None, trigger=None, agent=None):
        """The legacy log's row, checked as the chain row it mirrors: the rule and subject the request was decided on."""
        state = request.scope.get("state", {})
        d, s = state.get("decision"), state.get("subject")
        if call_id is None and eid and ESC_ID.fullmatch(eid):  # accept, transfer and hand-back name the escalation, never the call: join them
            try:
                call_id = eng.store.get(eid).call_id
            except Exception as e:
                log.warning("escalation %s: call not joined for the audit row: %s", eid, type(e).__name__)
                call_id = None
        try:
            ev = AuditEvent(kind="outcome", action=action, decision="ok" if outcome == "ok" else "error",
                            rule_id=d.rule_id if d else "P-ERR", reason=reason, subject=SubjectRef(identity=s and s.identity),
                            call_id=call_id, resource=resource(eid))
        except Exception as e:  # an audit row that fails its own checks is dropped, never written unchecked
            log.error("staff audit row dropped (%s): %s", action, type(e).__name__)
            return
        trace = store.trace_of(ev.call_id) if ev.call_id else None  # a call's row carries its trace id, as app.audit's do
        write_rows([{"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "call_id": ev.call_id,
                     "customer_id": None, "action": ev.action, "outcome": outcome, "reason": ev.reason,
                     "resource": ev.resource, **({"queue": queue} if queue else {}), **({"trigger": trigger} if trigger else {}), **({"acting_agent": agent} if agent else {}), **({"trace_id": trace[0]} if trace else {}), **staff_of(request)}])

    @contextmanager
    def logged(request, rec):
        """The legacy log's one row for a route: ok with rec.ok when the body returns, else the refusal's reason."""
        try:
            yield rec
        except Exception as e:
            refused = isinstance(e, RequestValidationError) or (isinstance(e, HTTPException) and e.status_code < 500)
            audit(request, rec.action, "refused" if refused else "error", reason_of(e), rec.eid, rec.call_id)
            raise
        audit(request, rec.action, "ok", rec.ok, rec.eid, rec.call_id, rec.queue, rec.trigger, rec.agent)

    def refusing(fn):
        """fn(), with the engine's refusals raised as Refused (the fixed error body, the registered audit reason)."""
        try:
            return fn()
        except EscalationRefused as e:
            code = REFUSED.get(e.code, "conflict")
            raise Refused(code, "body_too_large" if e.code == "attachment_too_large" else None) from None
        except EscalationUnavailable:
            raise Refused("unavailable") from None
        except MediaUnavailable:
            raise Refused("media_unavailable") from None

    def closing(request: Request, x_staff_token: str = Header("")):
        """Every staff route: the staff token, then the one terminal row that closes the guard's attempt, in the chain and
        the legacy log alike, under the decided action, rule (P4D) and subject. A plain read writes no attempt, so no terminal row; a read registered state-changing (mine mints a token) gets both.
        The handler fills in the yielded Rec (escalation, call, reason when it returns)."""
        state = request.scope.get("state", {})
        rec = Rec(state.get("action", ""))
        if (who := staff_of(request)) and who.get("staff_id"):  # the chain row names the person on every staff route
            rec.who = (who["staff_id"], who.get("staff_role", "none"))
        spec = decider.actions.get(rec.action)
        changing = spec is not None and spec.state_changing and state.get("subject") is not None

        def chain(ok, reason):
            if changing:
                if rec.call_id is None and rec.eid and ESC_ID.fullmatch(rec.eid):
                    try:
                        rec.call_id = eng.store.get(rec.eid).call_id
                    except Exception as e:
                        log.warning("escalation %s: call not joined for the chain row: %s", rec.eid, type(e).__name__)
                decider.outcome(request, named(state["subject"], rec), rec.action, ok=ok, reason=reason, call_id=rec.call_id,
                                resource_ref=resource(rec.eid))
        try:
            auth(x_staff_token)
        except HTTPException as e:
            chain(False, e.detail)  # the legacy refusal row is staff_auth's own, folded per window
            raise
        with logged(request, rec) if changing else nullcontext():
            try:
                yield rec
            except Exception as e:
                chain(False, reason_of(e))
                raise
        chain(True, rec.ok)

    r = APIRouter(dependencies=[Depends(closing)])

    @r.put("/staff/presence")
    def set_presence(body: Presence, rec: Rec = Depends(closing), user: str = Depends(user_of)):
        try:
            eng.set_presence(user, body.state, body.reason, skills=body.skills, team=body.team)
        except EscalationRefused as e:
            raise Refused("bad_request" if str(e) == "bad_skills" else "move_not_allowed") from None
        return {"state": body.state}

    @r.post("/staff/heartbeat")
    def heartbeat(body: Page | None = None, user: str = Depends(user_of)):
        seen = eng.heartbeat(user, body.page if body else None)  # not audited: one row a few seconds per agent would drown the log
        return {"ok": True, "presence": seen[0] if seen else None, "reason": seen[1] if seen else None}

    @r.post("/staff/leaving")
    def leaving(body: Page | None = None, user: str = Depends(user_of)):
        eng.leaving(user, body.page if body else None)  # not audited, like the heartbeat; an escalation it moves writes its own rows
        return {"ok": True}

    @r.get("/staff/escalations/offers")
    def offers(user: str = Depends(user_of)):
        return {"offers": [{"eid": e.eid, "call_id": e.call_id, "priority": e.priority, "trigger": e.trigger,
                            "reason": e.reason, "offer_expires": e.offer_expires,
                            "summary": mask_display(str((e.attachment or {}).get("summary", ""))),
                            "verification": mask_display(str((e.attachment or {}).get("verification") or _KEYPAD_NOTE.get((e.attachment or {}).get("keypad_misses"), ""))),
                            "kind": e.kind,
                            "transferred_from": mask_display(str(v)) if (v := (e.attachment or {}).get("transferred_from")) else None}
                           for e in eng.queue_view("agent", user).escalations if e.state == "offered"]}

    @r.get("/staff/monitor")
    def monitor():
        return staff_monitor.view(ctx, eng)

    def history_of(e):
        """The desk sees the chat so far, masked as the caller's own stream masks it."""
        call = ctx.fresh(e.call_id)
        secrets_ = (call.get("keypad_token", ""), call.get("worker_token", ""))
        shown = [l for l in call.get("transcript") or [] if l.get("final", True) and l.get("who") in _ROLE]
        kept = shown[-HISTORY_LINES:]  # the oldest go first
        return {"history": [{"seq": l["seq"], "role": _ROLE[l["who"]], "text": mask(l["text"], secrets_, keep=kept_numbers(l))[:HISTORY_CHARS], "ts": l["at"]}  # cut after masking
                            for l in kept], "history_dropped": len(shown) - len(kept)}

    @r.get("/staff/escalations/mine")
    def mine(rec: Rec = Depends(closing), user: str = Depends(user_of)):
        """The caller's own open escalation, to restore the desk after a reload; never another user's. A fresh agent token
        only while connecting/live (the accept's mint, 60 s), and none left in the cache: a rejoin keeps the one identity."""
        rec.ok = "escalation state restored"
        with eng.lock:
            p = eng.store.presence(user)
            e = eng.store.open_owned_by(user)
            if e is None and p and p.state == "wrap_up":
                e = eng.store.last_final_owned_by(user)
            if e is None:
                return {"open": None, "presence": p and p.state, "reason": p and p.reason}
            rec.eid, rec.call_id = e.eid, e.call_id
            live = e.state in ("connecting", "live")
            token = None
            if live and e.kind != "chat":
                refusing(lambda: media.mint_token(e.call_id, user))  # MediaUnavailable -> 503 media_unavailable, as accept
                token = media.tokens.pop((e.call_id, user), None)
            out = {"eid": e.eid, "call_id": e.call_id, "state": e.state if live else "wrap_up", "kind": e.kind,
                   "room": f"call-{e.call_id}", "identity": f"{AGENT_PREFIX}{user}", "token": token,
                   "ws_url": os.environ.get("LIVEKIT_WS_URL") if token else None,
                   "history": [], "history_dropped": 0, "transferred": e.outcome == "transferred", "transferred_to": None}
            n = eng.store.open_escalation_of(e.call_id) if out["transferred"] else None
            if n is not None and n.trigger == "transfer" and (n.attachment or {}).get("transfer_of") == e.eid:  # this person's own hop only
                out["transferred_to"] = queue_name(n.qid)
            if e.kind == "chat":
                out.update(history_of(e))
            return {"open": out, "presence": p and p.state, "reason": p and p.reason}

    @r.post("/staff/escalations/{eid}/accept")
    def accept(eid: str, rec: Rec = Depends(closing), user: str = Depends(user_of)):
        rec.eid, rec.ok = eid, "escalation offer accepted"
        def f():
            with eng.lock:  # one accept at a time: the second sees the first's move, and the token stays with the winner
                e = eng.store.get(eid)
                p = eng.store.presence(user)
                if e and e.state == "offered" and e.offered_to == user and not (p and pres.signed_in(p, ctx.wall())):
                    raise Refused("session_expired")
                m = eng.accept(user, eid)
                token = media.tokens.pop((e.call_id, user), None)
                if e.kind == "chat":  # a chat caller has no room track to wait for: the person is live at accept
                    m = eng.track_seen(e.call_id)
            out = {"eid": m.eid, "state": m.state, "token": None if e.kind == "chat" else token, "room": f"call-{e.call_id}", "identity": f"{AGENT_PREFIX}{user}",
                   "kind": e.kind, "ws_url": os.environ.get("LIVEKIT_WS_URL")}  # the same setting the caller's page is given
            if e.kind == "chat":
                out.update(history_of(e))
            return out
        return refusing(f)

    @r.post("/staff/escalations/{eid}/decline")
    def decline(eid: str, rec: Rec = Depends(closing), user: str = Depends(user_of)):
        rec.eid, rec.ok = eid, "escalation offer declined"
        m = refusing(lambda: eng.decline(user, eid))
        return {"eid": m.eid, "state": m.state}

    @r.post("/staff/escalations/{eid}/say")
    def say(eid: str, body: Say, rec: Rec = Depends(closing), user: str = Depends(user_of)):
        rec.eid, rec.ok = eid, "escalation person turn"
        refusing(lambda: eng.say(user, eid, mask_display(body.text)))
        return {"ok": True}

    def queue_name(qid):
        return next((q.name for q in eng.store.queues() if q.qid == qid), None)

    @r.get("/staff/escalations/handled")
    def handled(user: str = Depends(user_of), offset: int = Query(0, ge=0, le=10_000)):
        """The caller's own handled escalations, newest first, HANDLED_PAGE a page: the call id's last 4, channel, line, accept time,
        length, the wrap-up disposition (a closed set, nothing else), lost to a take-over or never connected (the connect ran out
        and the row went back to the queue), and whether a summary went with the offer. Keyed only on the
        vouched X-Staff-Id: no parameter names another person, and a user who handled nothing gets the same empty page."""
        def item(e, line):
            att, yours = e.attachment or {}, e.owner == user
            lost = att.get("taken_from")  # the owners a take-over replaced, in order; a row from before the list has only the mark
            taken = not yours and (user in lost if isinstance(lost, list) else bool(att.get("taken_over")))  # else the connect ran out (R9)
            took = yours and isinstance(at := att.get("taken_over_at"), (int, float))  # this person took the row over: their part starts then
            start = at if took else e.live_at or e.accepted_at
            when = at if took else e.accepted_at or e.queued_at if yours or taken else e.queued_at  # a lapsed connect: the row's queue time
            nxt = eng.store.transfer_of(e.eid) if yours and e.outcome == "transferred" else None
            return {"call": e.call_id[-4:], "channel": "chat" if e.kind == "chat" else "voice", "line": line if isinstance(line, str) else None,
                    "at": iso_z(when),
                    "seconds": round(e.ended_at - start) if yours and e.ended_at and start and e.ended_at >= start else None,  # a lost call's length is not this person's
                    "state": "live" if yours and e.state in OPEN_STATES else "ended",  # a row someone else holds now is over for this person
                    "disposition": e.outcome if yours and e.outcome in DISPOSITIONS else None,  # the engine writes other text there too
                    "taken_over": taken, "not_connected": not yours and not taken, "summary": bool((e.attachment or {}).get("summary")),
                    "transferred_to": queue_name(nxt.qid) if nxt else None}
        def page():
            with eng.lock:  # one reader of the shared connection at a time, as mine reads
                rows, total = eng.store.handled_by(user, HANDLED_PAGE, offset)
                return {"items": [item(e, line) for e, line in rows], "total": total, "offset": offset, "limit": HANDLED_PAGE}
        return refusing(page)  # a store that cannot be read is 503 unavailable

    @r.get("/staff/escalations/{eid}/transfer_targets")
    def transfer_targets(eid: str, user: str = Depends(user_of)):
        return {"queues": [{"qid": q.qid, "name": q.name, "open": o, "staffed": s}
                           for q, o, s in refusing(lambda: eng.transfer_targets(user, eid))]}

    transfers = Window(TRANSFERS_PER_MIN, 60.0)

    @r.post("/staff/escalations/{eid}/transfer")
    def transfer(eid: str, body: Transfer, rec: Rec = Depends(closing), user: str = Depends(user_of)):
        """The owner moves their live call to another queue; a retry after a lost answer gets the same answer."""
        rec.eid, rec.ok = eid, "escalation transferred"
        if not QID.fullmatch(body.qid):
            raise Refused("bad_request")
        if not transfers.admit(user, time.monotonic()):
            raise Refused("transfer_rate_limited")
        with eng.lock:  # the name read with the move: a queue edit cannot land between them
            done = (pre := eng.store.get(eid)) is not None and pre.state == "closed"  # the engine answers a closed row only as a retry
            m = refusing(lambda: eng.transfer(user, eid, body.qid))
            if done:
                rec.ok = "escalation transfer repeat"  # a retry moved nothing: not a second 'transferred'

            name = queue_name(body.qid)
        # the transfer's own result: a later offer is the receiving side's. "transferred": a retry after the new row ended (the old eid)
        return {"eid": m.eid, "state": "transferred" if m.state == "transferred" else "queued", "qid": body.qid, "name": name}

    @r.post("/staff/escalations/{eid}/hand_back")
    def hand_back(eid: str, body: HandBack | None = None, rec: Rec = Depends(closing), user: str = Depends(user_of)):
        """The owner gives the call back to the assistant. With a body: the closed summary the assistant reads on its next turn
        (written with the move, one transaction) and the disposition, saved at once so no wrap-up form is left open."""
        rec.eid, rec.ok = eid, "escalation handed back"
        if body is None:
            m = refusing(lambda: eng.hand_back_by(user, eid))
            return {"eid": m.eid, "state": m.state}
        with eng.lock:
            e = eng.store.get(eid) if ESC_ID.fullmatch(eid) else None
            if e is None or e.owner != user or e.state != "live":
                raise Refused("conflict")
            rec.call_id = e.call_id
            with ctx.mutate(e.call_id):
                m = refusing(lambda: eng.hand_back_by(user, eid))
                summary = {"done": list(dict.fromkeys(body.done)), "todo": list(dict.fromkeys(body.todo)), "mood": body.mood,
                           "identity_checked": body.identity_checked}
                hitl.hand_back(ctx.store.conn, e.call_id, user.lower(), summary, ctx.wall())  # /record carries it to the assistant
            rec.ok = "handed back with summary"
            try:
                state, _ = refusing(lambda: eng.wrapup_saved(user, body.disposition))
            except Refused:  # the hand-back and its summary are committed: a failed save must not answer as if they were not
                return {"eid": m.eid, "state": m.state, "presence": None, "disposition": body.disposition, "disposition_saved": False}
        return {"eid": m.eid, "state": m.state, "presence": state, "disposition": body.disposition}

    def _closed(call_id: str):
        """The engine's bookkeeping after a person ended a call. The end has happened either way."""
        try:  # outside any hold: the engine takes its lock itself
            eng.call_ended(call_id)
        except Exception as exc:
            log.error("escalation call_ended failed: %s", type(exc).__name__)

    @r.post("/staff/escalations/{eid}/end_call")
    def staff_end_call(eid: str, rec: Rec = Depends(closing), user: str = Depends(user_of)):
        """The owner of the live escalation ends the call (end reason staff_end). Call-state's one end: pending actions
        are cleared, the room is deleted so the caller's page shows the end, and the person goes to wrap-up (R15)."""
        rec.eid, rec.ok = eid, "staff ended call"
        with eng.lock:  # the ownership read with the end: a hand-back or take-over cannot land between them
            e = eng.store.get(eid) if ESC_ID.fullmatch(eid) else None
            if e is None or e.owner != user or e.state != "live" or end_call is None or call_ended(e.call_id):
                raise Refused("conflict")
            rec.call_id = e.call_id
            end_call(e.call_id)
        _closed(e.call_id)  # outside the lock
        return {"eid": eid, "state": "ended"}

    @r.post("/staff/calls/{call_id}/end")
    def end_by_staff(call_id: str, rec: Rec = Depends(closing), user: str = Depends(user_of), x_staff_role: str = Header("")):
        """A supervisor the console vouches for ends a stale or stuck call (end reason staff_end). The chain row and the
        audit row name them (rec.who); a call that has ended, or cannot be found, gets one answer."""
        rec.call_id = call_id if CALL_ID.fullmatch(call_id) else None
        rec.who = (user.lower(), x_staff_role or "none")
        rec.ok = "staff ended call"
        if x_staff_role != "supervisor":
            raise Refused("end_forbidden")
        if end_call is None or rec.call_id is None or call_ended(call_id):
            raise Refused("end_refused")
        end_call(call_id)
        _closed(call_id)
        return {"call_id": call_id, "state": "ended"}

    def relay(call_id, identity, event):
        """The staff identity the escalation was accepted by, and nobody else, moves it; a repeat of an event it already had changes nothing."""
        user = identity.removeprefix(AGENT_PREFIX)
        if not identity.startswith(AGENT_PREFIX) or not STAFF_ID.fullmatch(user):
            raise Refused("bad_request")
        def f():
            e = eng.store.open_escalation_of(call_id)
            if e is None and event == "participant_left" and eng.store.owner_of_call(call_id) == user:
                return {"state": None}  # the person leaves after their hand-back or end: nothing is open, nothing moves
            if e is None or e.owner != user:
                raise EscalationRefused("conflict")
            # owner=user: the engine checks the owner again in the move's own transaction, so a take-over since is refused
            if event == "track_published":
                if e.state != "live":
                    eng.track_seen(call_id, owner=user)
                else:  # idempotent: a repeat after live is no transition; a staff reconnect inside the grace cancels the pending handback
                    eng.media_ok(call_id, owner=user)
            else:
                eng.media_lost(call_id, ctx.wall(), owner=user)
            return {"state": eng.store.get(e.eid).state}
        return refusing(f)

    @r.post("/staff/calls/{call_id}/monitor")
    def monitor_start(call_id: str, body: MonitorBody, rec: Rec = Depends(closing), user: str = Depends(user_of), x_staff_role: str = Header("")):
        """Listen-in or whisper for a supervisor the console vouches for (X-Staff-Role). Tokens go back once, to the console, never logged."""
        rec.call_id = call_id if CALL_ID.fullmatch(call_id) else None
        rec.who = (user.lower(), x_staff_role or "none")
        if getattr(dispatcher, "remove_participant", None) is None or getattr(dispatcher, "list_participants", None) is None:
            raise Refused("media_unavailable")  # a session that cannot be ended is not started
        rec.ok = "monitor started"  # the role is Monitors.start's first check, before the call is looked at: a non-supervisor learns nothing about it
        try:
            call = ctx.fresh(call_id) if rec.call_id else None
        except HTTPException:
            call = None
        with eng.lock:
            e = eng.store.open_escalation_of(call_id) if call else None
            human = e.owner if e and e.state == "live" else None  # a chat call is refused below, by its channel
        live = bool(call) and call["state"] != "ended" and call.get("channel") != "chat"
        try:
            out = monitors.start(call_id, user, body.mode, role=x_staff_role, live=live, human=human)
        except Denied as d:
            raise Refused(d.code) from None
        t = out["tokens"]
        return {"mode": out["mode"], "ws_url": os.environ.get("LIVEKIT_WS_URL"), "expires_in": TOKEN_TTL,
                "listen": t[f"call-{call_id}"], "aside": t.get(f"call-{call_id}-aside")}

    take_overs = Window(TAKE_OVERS_PER_MIN, 60.0)

    @r.post("/staff/calls/{call_id}/take_over")
    def take_over(call_id: str, body: TakeOverBody, rec: Rec = Depends(closing), user: str = Depends(user_of), x_staff_role: str = Header("")):
        """A supervisor the console vouches for becomes the person on a live call (R14). Checks before the call is looked
        at: role, rate, a room that can be cleared. Any call it cannot take gets one answer. The answer is accept's handoff."""
        rec.call_id = call_id if CALL_ID.fullmatch(call_id) else None
        rec.who = (user.lower(), x_staff_role or "none")
        rec.ok = "escalation taken over"
        if x_staff_role != "supervisor":
            raise Refused("take_over_forbidden")
        if not take_overs.admit(user, time.monotonic()):
            raise Refused("take_over_rate_limited")
        if getattr(dispatcher, "remove_participant", None) is None:
            raise Refused("media_unavailable")  # the previous person could not be taken out of the room
        try:
            live = rec.call_id is not None and ctx.fresh(call_id)["state"] != "ended"
        except HTTPException:
            live = False
        try:
            with eng.lock:  # the previous owner read with the move
                pre = eng.store.open_escalation_of(call_id)
                if not live:  # nothing to take: the engine's own answer (a busy taker first, for any id)
                    m = eng.take_over(call_id, user, team=body.team)
                else:  # the move, the first-wins claim and the call's own change in one transaction
                    try:
                        with ctx.mutate(call_id) as call:
                            if call["state"] == "ended":
                                raise EscalationRefused("not_live")
                            kind = "chat" if call.get("channel") == "chat" else "voice"
                            m = eng.take_over(call_id, user, team=body.team,  # R14, or R21 with no person
                                              ai=(call["record"].active, kind, person_note(call, "supervisor")) if pre is None else None)
                            if hitl.take(ctx.store.conn, call_id, user.lower(), ctx.wall(), owner=pre.owner.lower() if pre and pre.owner else None) is None:
                                raise _Claimed()  # not an HTTP refusal: the whole transaction, the move included, rolls back
                            if taken is not None:
                                taken(call)  # the assistant's pending action is dropped with the move
                    except _Claimed:
                        media.tokens.pop((call_id, user), None)
                        raise Refused("take_over_claimed") from None
                    pre = pre or eng.store.get(m.eid)
                token = media.tokens.pop((call_id, user), None)
        except EscalationRefused as e:
            raise Refused("take_over_busy" if e.code == "taker_busy" else "take_over_refused") from None
        except EscalationUnavailable:
            raise Refused("unavailable") from None
        except MediaUnavailable:
            raise Refused("media_unavailable") from None
        rec.eid = m.eid
        if pre.kind != "chat" and pre.owner and pre.owner != user:
            try:  # their desk leaves on its own; this makes sure, as a monitor stop does. The move stands either way
                dispatcher.remove_participant(f"call-{call_id}", f"{AGENT_PREFIX}{pre.owner}")
            except Exception as exc:
                log.warning("take-over room removal failed: %s", type(exc).__name__)
        monitors.taken_over(call_id, user)  # the taker's own monitor-* identity leaves too; never raises, a failed removal is owed
        out = {"eid": m.eid, "state": m.state, "token": None if pre.kind == "chat" else token, "room": f"call-{call_id}",
               "identity": f"{AGENT_PREFIX}{user}", "kind": pre.kind, "ws_url": os.environ.get("LIVEKIT_WS_URL")}
        if pre.kind == "chat":
            out.update(history_of(pre))
        return out

    @r.delete("/staff/calls/{call_id}/monitor")
    def monitor_stop(call_id: str, rec: Rec = Depends(closing), user: str = Depends(user_of), x_staff_role: str = Header("")):
        rec.call_id = call_id if CALL_ID.fullmatch(call_id) else None
        if x_staff_role != "supervisor":
            raise Refused("forbidden")
        rec.who = (user.lower(), x_staff_role or "none")
        rec.ok = "monitor stopped"
        try:
            monitors.stop(call_id, user)  # removes the participant from LiveKit; if that fails the monitor stays and the answer is a 503
        except Denied as d:
            raise Refused(d.code) from None
        return {"ok": True}

    @r.post("/staff/calls/{call_id}/monitor/renew")
    def monitor_renew(call_id: str, user: str = Depends(user_of), x_staff_role: str = Header("")):
        """The console renews while the supervisor's page is open and the role still holds; a lapse ends the monitor. Not audited, like the heartbeat."""
        try:
            monitors.renew(call_id, user, role=x_staff_role)
        except Denied as d:
            raise Refused(d.code) from None
        return {"ok": True}

    @r.get("/staff/escalations/aside")
    def aside(user: str = Depends(user_of)):
        """The human agent's subscribe-only token for the aside room, only while a whisper to this person is open on their live call."""
        with eng.lock:
            e = eng.store.open_owned_by(user)  # only an open (connecting or live) escalation; a whisper exists only toward this person
            call_id = e.call_id if e else None
        if not call_id or not monitors.whisper_open(call_id, user):
            return {"aside": None}
        try:
            token = agent_aside_token(lk_key, lk_secret, call_id, user, TOKEN_TTL)
        except ValueError:
            raise Refused("media_unavailable") from None
        return {"aside": {"token": token, "ws_url": os.environ.get("LIVEKIT_WS_URL")}}

    @r.get("/staff/routing/mode")
    def routing_mode_read(user: str = Depends(user_of)):
        return routing_state()

    def routing_state():
        version, by, at = eng.store.last_change("routing_mode")
        return {"mode": eng.store.setting("routing_mode") or 0, "version": version, "changed_by": by, "changed_at": at}

    @r.put("/staff/routing/mode")
    def routing_mode_set(body: RoutingMode, rec: Rec = Depends(closing), user: str = Depends(user_of)):
        rec.ok = "routing mode changed"
        with lock, eng.store.tx():  # the version check and both writes in one transaction
            if body.version != eng.store.last_change("routing_mode")[0]:
                raise Refused("conflict")
            old = eng.store.setting("routing_mode") or 0
            eng.store.set_setting("routing_mode", body.mode)
            if old != body.mode:
                eng.store.log_change(ctx.wall(), user, "routing_mode", old, body.mode, rec.ok)
            return routing_state()

    @r.get("/staff/routing")
    def routing_read(user: str = Depends(user_of)):
        return routing_doc()

    def routing_doc():
        doc = refusing(eng.routing)
        keys = ("qid", "name", "skills", "hours", "tz", "priority", "ring_s", "max_wait_s", "sl_target_s", "wrapup_s")
        return {"queues": [{k: getattr(q, k) for k in keys} for q in doc.queues], "queue_map": doc.queue_map,
                "skill_fallback_s": doc.skill_fallback_s}  # the shape PUT takes, so a read body can be saved back

    @r.put("/staff/routing")
    def routing_save(body: RoutingSave, rec: Rec = Depends(closing), user: str = Depends(user_of)):
        rec.ok = "routing saved"
        try:
            refusing(lambda: eng.save_routing(body.model_dump(), actor=user, reason=rec.ok))
        except RoutingError:
            raise Refused("invalid_routing") from None  # the engine's message names a field; the answer is fixed
        return routing_doc()

    @r.post("/staff/wrapup")
    def wrapup(body: Wrapup, rec: Rec = Depends(closing), user: str = Depends(user_of)):
        if body.disposition not in DISPOSITIONS:
            raise Refused("invalid_disposition")
        rec.ok = "escalation wrap-up saved"
        state, eid = refusing(lambda: eng.wrapup_saved(user, body.disposition))  # ready, or the state a late save left alone
        rec.eid, rec.call_id = eid, eid and eng.store.get(eid).call_id  # the row written, or none
        return {"state": state, "disposition": body.disposition}

    # worker routes: the call's own worker token, like /closed (not the staff token). The gate writes the chain's terminal
    # row (a raised Refused is a refusal there too); `logged` writes the legacy one.
    w = APIRouter()

    def waiting(call_id):
        e = eng.store.open_escalation_of(call_id)
        return {"waiting": e is not None and e.state == "queued"}  # the only state a cancel moves

    def raise_logged(call_id: str, request: Request):
        """A dependency, so the legacy row also covers a body that fails validation (422) and an unexpected error (500)."""
        with logged(request, Rec("escalation.raise", call_id=call_id, ok="escalation queued")) as rec:
            yield rec

    @w.post("/calls/{call_id}/escalate")
    def escalate(call_id: str, body: Escalate, request: Request, authorization: str = Header(""), _gate=ctx.gate("escalation.raise"),
                 rec: Rec = Depends(raise_logged)):
        call = ctx.worker_call(call_id, authorization)
        # the caller's yes to an offer made for a tool result over its limit: the row, its metric and the Desk say over_limit, as the flow path does
        trigger = "over_limit" if body.trigger == "caller_request" and over_limit_offer(call.get("flow")) else body.trigger
        m = refusing(lambda: eng.trigger(call_id, call["record"].active, trigger, body.reason,
                                         attachment=body.attachment.model_dump() if body.attachment else person_note(call, body.reason),
                                         kind="chat" if call.get("channel") == "chat" else "voice",
                                         admit=(lambda: ctx.escalation_gate(call_id)) if ctx.escalation_gate else None))
        rec.eid, rec.trigger = m.eid, trigger
        rec.agent = body.trigger == "ai_flag" and call["record"].active or None
        rec.queue = m.eid and getattr(eng.store.get(m.eid), "qid", None)
        if m.eid is None:  # the per-peer cap: no row, the fixed line, the call stays with the AI
            rec.ok = request.scope.setdefault("state", {})["act_reason"] = "escalation limit"  # the chain row too, still ok
        if m.mode == "waiting":
            enter_escalate_step(ctx, call_id, consent=body.trigger in CONSENT)
        return {"eid": m.eid, "state": m.state, "mode": m.mode, "directives": eng.directive_json(call_id, 0)}

    @w.post("/calls/{call_id}/escalation/cancel")
    def cancel(call_id: str, request: Request, authorization: str = Header(""), _gate=ctx.gate("escalation.cancel", attrs=waiting)):
        ctx.worker_call(call_id, authorization)
        with logged(request, Rec("escalation.cancel", call_id=call_id, ok="escalation closed")) as rec:
            m = refusing(lambda: eng.cancel(call_id))
            rec.eid = m.eid
            return {"eid": m.eid, "state": m.state, "mode": m.mode}

    @w.post("/calls/{call_id}/escalation/media")
    def worker_media(call_id: str, body: WorkerMedia, request: Request, authorization: str = Header(""), _gate=ctx.gate("escalation.media")):
        """The call's own worker saw the staff participant's audio track appear or the participant leave (the room is the witness)."""
        ctx.worker_call(call_id, authorization)
        with logged(request, Rec("escalation.media", call_id=call_id, ok="escalation live" if body.event == "track_published" else "ok")) as rec:
            e = eng.store.open_escalation_of(call_id)
            rec.eid = e and e.eid
            if e and e.state == "live" and body.event == "track_published":
                rec.ok = "ok"  # a repeat: no second 'escalation live' row
            return relay(call_id, body.identity, body.event)

    @w.get("/calls/{call_id}/directives")
    async def directives(call_id: str, after: int = Query(0, ge=0, le=2**62), wait: float = Query(0, ge=0, le=30, allow_inf_nan=False),
                   mode: str | None = Query(None, pattern="^(active|waiting|passive)$"), authorization: str = Header(""),
                   _gate=ctx.gate("escalation.read")):
        ctx.worker_call(call_id, authorization)
        end = time.monotonic() + wait
        while True:  # polls the store without holding the lock between reads
            out = await asyncio.to_thread(eng.directive_json, call_id, after)
            now_mode = await asyncio.to_thread(eng.mode, call_id)
            if out or time.monotonic() >= end or (mode is not None and now_mode != mode):  # a mode change (e.g. hand_back) wakes the poll
                return {"directives": out, "mode": now_mode}
            await asyncio.sleep(0.25)

    r.routes.extend(w.routes)
    return r, eng
