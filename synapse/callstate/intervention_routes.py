"""The observer's intervention and verdict writes, and the supervisor's coach note. Closed codes only: a reason or a
signal list is accepted so the client's fields are not a 422, and never stored.

  POST /calls/{id}/interventions          observer identity (P36): coach, lock, flag, each only when listed
  POST /calls/{id}/turns/{turn}/verdict   observer identity (P36): pass, block, error (recorded; gates nothing)
  POST /staff/calls/{id}/coach            console identity (P4D) with X-Staff-Role supervisor: a coach code

Call-state decides, not the observer. A kind outside OBSERVER_INTERVENTIONS (default empty: score-only) answers 409 with a
refused audit row; `end` is never accepted, and nothing moves the call to another agent. Each post cites up to 8 signal event seqs as evidence: each must be a
`call.signal` row of this call on one of its newest EVIDENCE_LINES transcript lines, one must back the kind
(interventions.EVIDENCE), and `turn` must be the newest evidence turn; else 409, audited. One row per (call, kind, turn): a
repeat answers 204 and changes nothing. The audit row names the peer certificate and the evidence seqs.

Effects: lock sets the call's guard lock (the one every action already obeys) and asks for a person, as the worker's guard
flag does. Coach stores a code the worker adds, once, to the assistant's next turn. Flag is recorded and shown on the
supervisor wall; it does not move the call. A coach note during an open review or a wait for a person is refused."""
import json
import logging
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Path as PathParam, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from synapse.versioned import iso_z
from synapse.callstate import hitl
from synapse.callstate.ctx import Ctx
from synapse.callstate.staff_auth import staff_auth
from synapse.interventions import COACH_NOTES, EVIDENCE, KINDS

log = logging.getLogger(__name__)
EVIDENCE_LINES = 6  # about the last 3 turns: a caller line and an answer each


class InterventionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal[(*KINDS, "end")]  # type: ignore[valid-type]  # end is parsed only to be refused and audited
    turn: int = Field(ge=0)
    evidence: list[int] = Field(min_length=1, max_length=8)  # call.signal event seqs
    code: str | None = None
    reason: str = Field("", max_length=200)  # never stored
    signals: list[str] = Field(default_factory=list, max_length=8)  # never stored

    @model_validator(mode="after")
    def _closed(self):
        if (self.kind == "coach") != (self.code is not None) or (self.code is not None and self.code not in COACH_NOTES):
            raise ValueError("code")
        if any(len(s) > 80 for s in self.signals):
            raise ValueError("signals")
        return self


class VerdictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    verdict: Literal["pass", "block", "error"]
    risk: Literal["none", "low", "medium", "high"]
    reason: str = Field("", max_length=200)  # never stored


class CoachBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str

    @model_validator(mode="after")
    def _closed(self):
        if self.code not in COACH_NOTES:
            raise ValueError("code")
        return self


def router(ctx: Ctx, *, waiting, allowed: frozenset[str], ask_person, can_ask_person=lambda: True) -> APIRouter:
    """waiting(call_id) -> bool: a person is being waited for (an escalation in the queue). allowed: the kinds the observer may
    post (OBSERVER_INTERVENTIONS). ask_person(call_id): after a lock is committed, ask for a person once per call, as the
    worker's guard flag does; it logs its own failures and never undoes the lock. can_ask_person() -> bool: the escalation
    engine is on; without it a lock is refused, so no caller is ever locked out with no person asked."""
    r = APIRouter()
    auth = staff_auth(ctx)

    def at() -> str:
        return iso_z(ctx.wall())

    def event(call, kind: str, data: dict) -> None:
        ctx.store.add_events([{"call_id": call["id"], "trace_id": call.get("trace_id"), "at": at(), "kind": kind, "data": data,
                               "replaces": "name"}])

    def coach(call: dict, code: str, source: str, **why) -> None:
        """One coach note, inside the caller's `mutate`: the cap, the gap and the hold check are one step with the write."""
        now = ctx.wall()
        refusal = ("review open" if hitl.open_for(ctx.store.conn, call["id"]) else
                   "waiting for a person" if waiting(call["id"]) else hitl.coach_refusal(ctx.store.conn, call["id"], now))
        if refusal:
            ctx.audit(call, "coach", "refused", refusal, **why)
            log.warning("coach refused: %s call=%s", refusal, call["id"][:8])  # loud: a dropped note is never silent
            raise HTTPException(409, refusal)
        hitl.add_intervention(ctx.store.conn, call["id"], "coach", code, source, why.get("turn"), now)
        event(call, "call.intervention", {"name": "coach", "value": code, "source": source})
        ctx.audit(call, "coach", "allowed", "coach note stored", **why)

    def evidence_refusal(call: dict, body: InterventionBody) -> str | None:
        """None when every cited seq is a fresh call.signal of this call, one backs the kind and `turn` is the newest cited."""
        seqs = sorted(set(body.evidence))
        rows = ctx.store.conn.execute(f"SELECT call_id, kind, data FROM call_events WHERE seq IN ({','.join('?' * len(seqs))})",
                                      seqs).fetchall()
        if len(rows) != len(seqs) or any(c != call["id"] or k != "call.signal" for c, k, _ in rows):
            return "evidence invalid"
        found = [json.loads(d) for _, _, d in rows]
        recent = [line["seq"] for line in call.get("transcript") or []][-EVIDENCE_LINES:]
        if not recent or any(f.get("turn") not in recent for f in found):
            return "evidence stale"
        if body.turn != max(f["turn"] for f in found):
            return "evidence invalid"
        if not any((f.get("name"), f.get("value")) in EVIDENCE[body.kind] for f in found):
            return "evidence does not back it"
        return None

    @r.post("/calls/{call_id}/interventions", status_code=204)
    def intervention(call_id: str, body: InterventionBody, request: Request):
        ctx.fresh(call_id)  # 404 for an unknown call
        why = {"actor": (request.scope.get("state") or {}).get("peer") or "observer", "evidence": sorted(set(body.evidence)),
               "turn": body.turn}
        escalate = False
        with ctx.mutate(call_id) as call:
            if call["state"] == "ended":
                raise HTTPException(409, "call ended")
            if body.kind not in allowed:  # end always lands here
                ctx.audit(call, "intervention", "refused", "intervention not allowed", **why)
                raise HTTPException(409, "intervention not allowed")
            if hitl.has_intervention(ctx.store.conn, call_id, body.kind, body.turn):
                return Response(status_code=204)  # a repeat of (call, kind, turn) changes nothing
            if refusal := evidence_refusal(call, body):
                ctx.audit(call, "intervention", "refused", refusal, **why)
                raise HTTPException(409, refusal)
            if body.kind == "lock" and not can_ask_person():
                ctx.audit(call, "intervention", "refused", "no person to ask", **why)
                raise HTTPException(409, "no person to ask")
            if body.kind == "lock":
                hitl.add_intervention(ctx.store.conn, call_id, "lock", None, "observer", body.turn, ctx.wall())
                call["guard_locked"] = True
                ctx.audit(call, "intervention", "allowed", "observer lock", **why)
                escalate = not call.get("guard_escalated")
            elif body.kind == "coach":
                coach(call, body.code, "observer", **why)
            else:  # flag: a wall alert; the call is not moved
                hitl.add_intervention(ctx.store.conn, call_id, "flag", None, "observer", body.turn, ctx.wall())
                event(call, "call.intervention", {"name": "flag", "value": "flag", "source": "observer"})
                ctx.audit(call, "intervention", "allowed", "observer flag", **why)
        if escalate:
            ask_person(call_id)  # after the lock is committed: a failure never undoes it
        return Response(status_code=204)

    @r.post("/calls/{call_id}/turns/{turn}/verdict", status_code=204)
    def verdict(call_id: str, body: VerdictBody, turn: int = PathParam(ge=0)):
        """Recorded for the trace and the wall only. "No verdict refuses every action" is not enforced: the observer is
        an optional profile, and a missing verdict must not change a call that never asked for one."""
        call = ctx.fresh(call_id)
        if call["state"] == "ended":
            raise HTTPException(409, "call ended")
        ctx.store.add_events([{"call_id": call_id, "trace_id": call.get("trace_id"), "at": at(), "kind": "call.verdict",
                               "data": {"turn": turn, "verdict": body.verdict, "risk": body.risk}}])
        return Response(status_code=204)

    @r.post("/staff/calls/{call_id}/coach", dependencies=[Depends(auth)])
    def staff_coach(call_id: str, body: CoachBody, x_staff_role: str = Header("")):
        """A JSON answer and staff_escalation's error body: the console's client reads both (a 204 or a bare detail is "down")."""
        try:
            if x_staff_role != "supervisor":  # the console vouches for the role; anything else fails closed
                raise HTTPException(403, "forbidden")
            with ctx.mutate(call_id) as call:
                if call["state"] == "ended":
                    raise HTTPException(409, "call ended")
                coach(call, body.code, "supervisor")
        except HTTPException as e:
            raise hitl.staff_refusal(e) from None
        return {"ok": True}

    return r
