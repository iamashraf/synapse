"""Staff review of a pending action (HITL phase 2): the worker's hold reads, the caller's cancel, and the desk's list, claim and
decision. call-state holds the record (hitl_reviews) and the gate (run_action); these routes only move the record.

  GET  /calls/{id}/review?id=          the call's worker: the state of its review (hold polls this)
  POST /calls/{id}/review/cancel       the call's worker: the caller said the cancel phrase
  GET  /staff/approvals                console identity, X-Staff-Id and X-Staff-Role: open reviews this role may decide
  POST /staff/approvals/{id}/claim     the same: first claim wins (compare-and-set), a 30 s lease
  POST /staff/approvals/{id}/decide    the same: approve, reject or edit (a closed card choice), by the claimant, on its version
  GET  /staff/calls/{id}/correction    the same: what a person may correct on the call now (the pending card, the other eligible cards)
  POST /staff/calls/{id}/correct       the same: correct it (a closed field, a handle, the handle seen); the caller hears it again
  POST /staff/calls/{id}/review-scores the same: a saved scorecard's closed yes/partly/no per item and its revision, scored by the X-Staff-Id person

Every answer is ids, codes, card kinds and statuses: no caller text, no card number. Nothing ever defaults to approve.
"""
import functools
import re
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from synapse.ids import HEX32 as CALL_ID, STAFF_ID
from synapse.callstate import graphexec, hitl
from synapse.callstate.ctx import Ctx
from synapse.callstate.review_rules import ROLES
from synapse.callstate.scores import HUMAN_ITEMS, Score
from synapse.callstate.staff_auth import staff_auth
from synapse.guard import mask_display
from synapse.interventions import NOTE_MAX, REJECT_REASONS

SCORER_ROLES = re.compile(r"[a-z_]{1,32}(,[a-z_]{1,32}){0,7}")
RID = re.compile(r"[0-9a-f]{16}")
_TAG = str.maketrans("0123456789", "GHJKLMNPQR")  # as the wall: no digit run leaves in a label


class CancelBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=RID.pattern)


class ClaimBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: StrictInt = Field(ge=1)


class DecideBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outcome: Literal["approve", "reject", "edit"]
    version: StrictInt = Field(ge=1)
    card: str | None = Field(None, pattern=r"card-[0-9]{1,2}")  # edit only: a handle of the caller's own cards
    reason: Literal[REJECT_REASONS] | None = None  # reject only: a closed code; the caller hears its fixed line
    note: str | None = Field(None, max_length=NOTE_MAX)  # staff text: stored masked for Explain, never relayed


class FixBody(BaseModel):
    """A closed field name and the call's own handles: the value the person picked and the one they saw (compare-and-set)."""
    model_config = ConfigDict(extra="forbid")
    field: Literal["card"]
    value: str = Field(pattern=r"card-[0-9]{1,2}")
    current: str = Field(pattern=r"card-[0-9]{1,2}")


class CardBody(BaseModel):
    """The scorecard's closed answers only: the comments stay in the console store."""
    model_config = ConfigDict(extra="forbid")
    scores: dict[Literal[HUMAN_ITEMS], Literal["yes", "partly", "no"]] = Field(min_length=1)
    revision: StrictInt = Field(ge=1, le=2 ** 31 - 1)  # the console store's version of this call's scorecard: 1, then 2 on a rescore


OUTCOME = {"approve": "approved", "reject": "rejected", "edit": "edited"}


def staff_errors(fn):
    """The desk's routes answer in staff_escalation's fixed error body (the console reads its codes); worker routes keep theirs."""
    @functools.wraps(fn)
    def run(*a, **kw):
        try:
            return fn(*a, **kw)
        except HTTPException as e:
            raise hitl.staff_refusal(e) from None
    return run


def _label(call_id: str) -> str:
    return "Call ref " + call_id[-4:].upper().translate(_TAG)


def router(ctx: Ctx, *, cards, decided, release, audit_as, shown, fix_view=None, fix_field=None) -> APIRouter:
    """fix_view(call) -> the desk's correction view or None; fix_field(call, field, value, current, actor, staff) corrects it (raises).
    cards(call, tool) -> [{card, kind, status, eligible, card_id}]; decided(call, rev, outcome, card_id); release(call, event);
    audit_as(call, action, outcome, reason, actor); shown(call, last4) masks the last 4 below the strong tier."""
    r = APIRouter()
    auth = staff_auth(ctx)
    bank = ctx.store.conn

    def who(x_staff_id: str, x_staff_role: str) -> tuple[str, set[str]]:
        roles = set(x_staff_role.split(","))  # the console sends every approver role the person holds
        if not STAFF_ID.fullmatch(x_staff_id) or not roles <= set(ROLES):
            raise HTTPException(403, "forbidden")  # the console vouches for both; anything else fails closed
        return x_staff_id, roles

    def view(call, rev, now) -> dict:
        own = cards(call, rev["tool"])
        current = next((c for c in own if c["card_id"] == rev["card_id"]), None)
        lease = (rev["lease_until"] or 0) - now if rev["state"] == "claimed" else None
        return {"id": rev["id"], "call_id": call["id"], "caller_label": _label(call["id"]),
                "line": (call.get("flow") or {}).get("line") or "Unknown line", "tool": rev["tool"], "state": rev["state"],
                "card": current and {k: current[k] for k in ("card", "kind", "status")},
                "options": [{k: c[k] for k in ("card", "kind", "status")} for c in own if c["eligible"] and c["card_id"] != rev["card_id"]]
                           if "card" in rev["edit"] else [],
                "payload": (rev["args"] or {}).get("payload"),  # exactly what the run will use, as the review row keeps it
                "approvers": rev["approvers"], "editable": rev["edit"], "deadline_in": round(max(0.0, rev["deadline"] - now), 1),
                "claimed_by": rev["claimed_by"] if lease and lease > 0 else None,
                "lease_in": round(lease, 1) if lease and lease > 0 else None, "version": rev["version"]}

    # --- the worker's side

    @r.get("/calls/{call_id}/review")
    def review_state(call_id: str, id: str = Query(pattern=RID.pattern),
                     _gate=ctx.gate("call.review_read")):
        with ctx.mutate(call_id) as call:  # the invariant runs at the end: a lapsed deadline is a timeout by the time this answers
            pass
        rev = hitl.latest_for(bank, call_id, id)
        if rev is None:
            raise HTTPException(404, "not found")
        out = {"id": rev["id"], "state": rev["state"], "deadline_in": round(max(0.0, rev["deadline"] - ctx.wall()), 1)}
        if rev["state"] == "rejected" and (code := (rev["args"].get("feedback") or {}).get("reason")):
            out["reason"] = code  # a closed code only: the worker says its fixed line; the note never leaves call-state's staff side
        if rev["state"] in ("approved", "edited"):
            call = ctx.fresh(call_id)
            handle = next((h for h, c in call["handles"].items() if c == rev["card_id"]), None)
            row = bank.execute("SELECT kind, last4 FROM cards WHERE card_id=?", (rev["card_id"],)).fetchone()
            if row is not None:  # a card action; a dispute's review names a transaction, read back from its request
                out |= {"card": handle, "kind": row[0], "last4": shown(call, row[1])}  # the read-back names the card the person approved
        return out

    @r.post("/calls/{call_id}/review/cancel")
    def review_cancel(call_id: str, body: CancelBody, x_caller_sid: str = Header(""), _gate=ctx.gate("call.review_cancel")):
        with ctx.mutate(call_id) as call:
            ctx.check_caller(call, x_caller_sid, chat_ok=True)
            if (call.get("pending") or {}).get("review") != body.id or not hitl.close(bank, body.id, "cancelled", ctx.wall()):
                raise HTTPException(409, "review not open")
            release(call, "rejected")
            audit_as(call, "review", "allowed", "review cancelled", None)
        return {"state": "cancelled"}

    # --- the desk's side

    def open_one(rid: str):
        rev = hitl.get(bank, rid) if RID.fullmatch(rid) else None
        if rev is None:
            raise HTTPException(404, "not found")
        return rev

    @r.get("/staff/approvals", dependencies=[Depends(auth)])
    @staff_errors
    def approvals(x_staff_id: str = Header(""), x_staff_role: str = Header("")):
        user, role = who(x_staff_id, x_staff_role)
        for rev in hitl.all_open(bank):  # a lapsed deadline closes here too, so the desk never shows a dead review
            if ctx.wall() >= rev["deadline"]:
                with ctx.mutate(rev["call_id"]):
                    pass
        now, out = ctx.wall(), []
        for rev in hitl.all_open(bank):
            if role & set(rev["approvers"]):
                out.append(view(ctx.fresh(rev["call_id"]), rev, now))
        return {"approvals": out, "server_time": now}

    @r.post("/staff/approvals/{rid}/claim", dependencies=[Depends(auth)])
    @staff_errors
    def claim(rid: str, body: ClaimBody, x_staff_id: str = Header(""), x_staff_role: str = Header("")):
        user, role = who(x_staff_id, x_staff_role)
        rev = open_one(rid)
        with ctx.mutate(rev["call_id"]) as call:
            rev, now = hitl.get(bank, rid), ctx.wall()  # read again under the call's lock
            if not role & set(rev["approvers"]):
                audit_as(call, "review_claim", "refused", "not an approver", user)
                raise HTTPException(403, "forbidden")
            if rev["version"] != body.version or not hitl.claimable(rev, user, now) or not hitl.claim(bank, rev, user, now):
                audit_as(call, "review_claim", "refused", "review not claimable", user)
                raise HTTPException(409, "review not claimable")
            audit_as(call, "review_claim", "allowed", "review claimed", user)
            rev = hitl.get(bank, rid)
            return view(call, rev, now)

    @r.post("/staff/approvals/{rid}/decide", dependencies=[Depends(auth)])
    @staff_errors
    def decide(rid: str, body: DecideBody, x_staff_id: str = Header(""), x_staff_role: str = Header("")):
        user, role = who(x_staff_id, x_staff_role)
        rev = open_one(rid)
        outcome = OUTCOME[body.outcome]
        with ctx.mutate(rev["call_id"]) as call:
            rev, now = hitl.get(bank, rid), ctx.wall()
            if not role & set(rev["approvers"]):
                audit_as(call, "review_decide", "refused", "not an approver", user)
                raise HTTPException(403, "forbidden")
            card_id = None
            if outcome == "edited":
                pick = next((c for c in cards(call, rev["tool"]) if c["card"] == body.card), None)
                if "card" not in rev["edit"] or pick is None or not pick["eligible"] or pick["card_id"] == rev["card_id"]:
                    audit_as(call, "review_decide", "refused", "edit not allowed", user)
                    raise HTTPException(422, "edit not allowed")
                card_id = pick["card_id"]
            elif body.card is not None:
                raise HTTPException(422, "edit not allowed")
            if body.reason is not None and outcome != "rejected":
                raise HTTPException(422, "reason only on reject")
            note = " ".join(mask_display(body.note or "").split())[:NOTE_MAX]
            fb = {k: v for k, v in (("reason", body.reason), ("note", note)) if v}
            # the compare-and-set comes before any other write: a refusal here leaves nothing changed
            if (call.get("pending") or {}).get("review") != rid or not hitl.decide(bank, rev, user, outcome, body.version, now, card_id,
                                                                                            {**rev["args"], "feedback": fb} if fb else None):
                audit_as(call, "review_decide", "refused", "review stale", user)
                raise HTTPException(409, "review stale")
            with graphexec.decided_by("staff", user):  # a graph-engine call's timeline names the person who decided
                decided(call, hitl.get(bank, rid), outcome, card_id)
            audit_as(call, "review_decide", "allowed", hitl.REASON[outcome] + (f": {body.reason}" if body.reason else ""), user)
        return {"id": rid, "state": outcome}

    # --- a person corrects a captured field of the pending action (phase 4): kind field_fix

    def staff_of(user: str, role: str) -> dict:
        return {"staff_id": user, "staff_role": role if isinstance(role, str) else ",".join(sorted(role))}

    def live_call(call_id: str) -> dict:
        try:
            call = ctx.fresh(call_id) if CALL_ID.fullmatch(call_id) else None
        except HTTPException:
            call = None
        if call is None or call["state"] == "ended":
            raise HTTPException(404, "not found")  # unknown, malformed and ended look the same
        return call

    @r.get("/staff/calls/{call_id}/correction", dependencies=[Depends(auth)])
    @staff_errors
    def correction(call_id: str, x_staff_id: str = Header(""), x_staff_role: str = Header("")):
        who(x_staff_id, x_staff_role)
        call = live_call(call_id)
        return {"call_id": call_id, "caller_label": _label(call_id), "correction": fix_view(call)}

    @r.post("/staff/calls/{call_id}/correct", dependencies=[Depends(auth)])
    @staff_errors
    def correct(call_id: str, body: FixBody, x_staff_id: str = Header(""), x_staff_role: str = Header("")):
        user, role = who(x_staff_id, x_staff_role)
        live_call(call_id)
        with ctx.mutate(call_id) as call:
            out = fix_field(call, body.field, body.value, body.current, user, staff_of(user, role))
        return {"call_id": call_id, **out}

    @r.post("/staff/calls/{call_id}/review-scores", dependencies=[Depends(auth)])
    def review_scores(call_id: str, body: CardBody, x_staff_id: str = Header(""), x_staff_role: str = Header("")):
        if not STAFF_ID.fullmatch(x_staff_id) or not SCORER_ROLES.fullmatch(x_staff_role):
            raise HTTPException(403, "forbidden")  # the scorer is the console's authenticated person, never a body field
        meta = {"revision": body.revision, "supersedes": body.revision - 1 or None, "scorer": x_staff_id, "role": x_staff_role}
        call = ctx.fresh(call_id)  # 404 for an unknown call
        for item, result in body.scores.items():  # one id per (call, item, revision): a rescore is a new score, a retry is the same id
            ctx.scores.put(Score(call_id, 0, f"review_human_{item}", result, call.get("trace_id"), metadata=meta, key=f"r{body.revision}"))
        return {"call_id": call_id}

    return r
