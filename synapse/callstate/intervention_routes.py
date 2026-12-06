"""The observer's intervention and verdict writes, and the supervisor's coach note. Closed codes only: a reason or a
signal list is accepted so the client's fields are not a 422, and never stored.

  POST /calls/{id}/interventions          observer identity (P36): coach, redirect, lock, end, flag
  POST /calls/{id}/turns/{turn}/verdict   observer identity (P36): pass, block, error (recorded; gates nothing)
  POST /staff/calls/{id}/coach            console identity (P4D) with X-Staff-Role supervisor: a coach code

Effects: lock sets the call's guard lock (the one every action already obeys). End ends the call and removes the caller from
the room. Coach stores a code the worker adds, once, to the assistant's next turn. Flag and redirect are recorded and shown on
the supervisor wall; neither moves the call. A coach note during an open review or a wait for a person is refused, never queued."""
import logging
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Path as PathParam, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from synapse.versioned import iso_z
from synapse.callstate import hitl
from synapse.callstate.ctx import Ctx
from synapse.callstate.staff_auth import staff_auth
from synapse.interventions import COACH_NOTES, KINDS
from synapse.specialists import FRONT_DOOR

log = logging.getLogger(__name__)


class InterventionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal[KINDS]  # type: ignore[valid-type]
    turn: int = Field(ge=0)
    code: str | None = None
    target: str | None = None
    reason: str = Field("", max_length=200)  # never stored
    signals: list[str] = Field(default_factory=list, max_length=8)  # never stored

    @model_validator(mode="after")
    def _closed(self):
        if (self.kind == "coach") != (self.code is not None) or (self.code is not None and self.code not in COACH_NOTES):
            raise ValueError("code")
        if (self.kind == "redirect") != (self.target is not None) or self.target not in (None, FRONT_DOOR):
            raise ValueError("target")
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


def router(ctx: Ctx, *, end_call, ended, remove_caller, waiting) -> APIRouter:
    """end_call(call_id, detail): ends the call (audited), under ctx.lock. ended(call_id): after the lock is released, the
    end's follow-up (the escalation engine). remove_caller(call): best effort, raises on failure.
    waiting(call_id) -> bool: a person is being waited for (an escalation in the queue)."""
    r = APIRouter()
    auth = staff_auth(ctx)

    def at() -> str:
        return iso_z(ctx.wall())

    def event(call, kind: str, data: dict) -> None:
        ctx.store.add_events([{"call_id": call["id"], "trace_id": call.get("trace_id"), "at": at(), "kind": kind, "data": data,
                               "replaces": "name"}])

    def coach(call_id: str, code: str, source: str, turn: int | None) -> None:
        """One coach note, under the call's lock and in its transaction: the cap, the gap and the hold check are one step."""
        with ctx.mutate(call_id) as call:
            if call["state"] == "ended":
                raise HTTPException(409, "call ended")
            now = ctx.wall()
            why = ("review open" if hitl.open_for(ctx.store.conn, call_id) else
                   "waiting for a person" if waiting(call_id) else hitl.coach_refusal(ctx.store.conn, call_id, now))
            if why:
                ctx.audit(call, "coach", "refused", why)
                log.warning("coach refused: %s call=%s", why, call_id[:8])  # loud: a dropped note is never silent
                raise HTTPException(409, why)
            hitl.add_intervention(ctx.store.conn, call_id, "coach", code, source, turn, now)
            event(call, "call.intervention", {"name": "coach", "value": code, "source": source})
            ctx.audit(call, "coach", "allowed", "coach note stored")

    @r.post("/calls/{call_id}/interventions", status_code=204)
    def intervention(call_id: str, body: InterventionBody):
        ctx.fresh(call_id)  # 404 for an unknown call
        if body.kind == "coach":
            coach(call_id, body.code, "observer", body.turn)
            return Response(status_code=204)
        if body.kind == "end":
            with ctx.lock:  # the check, the row and the end in one hold: a hang-up in between ends the call alone, with no row
                with ctx.mutate(call_id) as call:
                    if call["state"] == "ended":
                        raise HTTPException(409, "call ended")
                    hitl.add_intervention(ctx.store.conn, call_id, "end", None, "observer", body.turn, ctx.wall())
                end_call(call_id, "observer end")
            ended(call_id)
            try:  # the caller leaves the room, so the worker's session ends too; the call is already ended either way
                remove_caller(ctx.fresh(call_id))
            except Exception as e:
                log.error("observer end: caller not removed: %s call=%s", type(e).__name__, call_id[:8])
            return Response(status_code=204)
        with ctx.mutate(call_id) as call:
            if call["state"] == "ended":
                raise HTTPException(409, "call ended")
            hitl.add_intervention(ctx.store.conn, call_id, body.kind, body.target, "observer", body.turn, ctx.wall())
            if body.kind == "lock":
                if not call.get("guard_locked"):
                    call["guard_locked"] = True
                    ctx.audit(call, "intervention", "allowed", "guard lock engaged")
            else:  # flag, redirect: a wall alert; the call is not moved
                event(call, "call.intervention", {"name": body.kind, "value": body.kind, "source": "observer"})
                ctx.audit(call, "intervention", "allowed", "observer flag" if body.kind == "flag" else "observer redirect")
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
            coach(call_id, body.code, "supervisor", None)
        except HTTPException as e:
            raise hitl.staff_refusal(e) from None
        return {"ok": True}

    return r
