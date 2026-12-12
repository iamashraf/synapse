"""POST /calls/{call_id}/signals: the observer service's one write. A fixed (name, value) pair per turn and the observer's reason,
masked here as a transcript line is. A post is a reading per (turn, name): a retry with the same value answers the first row's seq and
changes nothing; a new value is a new row, so the call keeps its reading history and an intervention's cited seqs stay put. The alert
reads the newest per name.

The route policy (P36) names the observer identity alone, so the route itself holds no credential."""
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from synapse import otel
from synapse.interventions import COACH_NOTES
from synapse.versioned import iso_z

from .ctx import Ctx
from .scores import Score
from .transcript import mask, tool_results

VALUES = {"sentiment": ("calm", "frustrated", "angry", "distressed"), "quality": ("ok", "weak", "unverifiable"),
          "guard": ("none", "low", "medium", "high", "error"),
          "supervisor": ("none", "coach", "flag", "lock", "error")}  # what was decided on the line: history only


class SignalBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    turn: int = Field(ge=0)
    name: Literal["sentiment", "quality", "guard", "supervisor"]
    value: str
    reason: str = Field("", max_length=200)
    by: Literal["rules", "model"] | None = None  # by, code and sent are the supervisor row's alone
    code: Literal[tuple(COACH_NOTES)] | None = None  # type: ignore[valid-type]
    sent: bool | None = None  # the proposal went to call-state

    @model_validator(mode="after")
    def _enum(self):
        if self.value not in VALUES[self.name]:
            raise ValueError("value")
        if self.name != "supervisor" and (self.by, self.code, self.sent) != (None, None, None):
            raise ValueError("supervisor fields")
        return self


def router(ctx: Ctx) -> APIRouter:
    r = APIRouter()

    @r.post("/calls/{call_id}/signals")
    def post_signal(call_id: str, body: SignalBody) -> dict:
        """{"seq": n}: the event's seq, which an intervention cites as its evidence."""
        call = ctx.fresh(call_id)  # 404 for an unknown call
        if call["state"] == "ended":
            raise HTTPException(409, "call ended")
        at = iso_z(ctx.wall())
        # final=False: every number run is withheld (a reason needs none), and the call's transcript cue window is not stepped
        secrets = (call.get("keypad_token", ""), call.get("worker_token", ""))
        reason = mask(body.reason, secrets, final=False)
        # what the reply was judged against, from call-state's own line, never from the observer: kept with the check
        tools = {"tools": next((tool_results(l, secrets) for l in call.get("transcript") or [] if l.get("seq") == body.turn), [])} \
            if body.name == "quality" else {}
        extra = body.model_dump(include={"by", "code", "sent"}, exclude_none=True)
        with ctx.lock:  # the lookup and the write are one step, so two retries of one turn make one row
            seen = ctx.store.signal_at(call_id, body.turn, body.name) if body.name != "supervisor" else None  # its rows are history, never a reading to dedupe
            if seen and seen[1] == body.value:
                return {"seq": seen[0]}
            [seq] = ctx.store.add_events([{"call_id": call_id, "trace_id": call.get("trace_id"), "at": at, "kind": "call.signal",
                                   "data": {"name": body.name, "value": body.value, "turn": body.turn, "reason": reason, **tools, **extra}}])
        # the Langfuse score targets call-state's own record of the call, never an id the observer sends
        if body.name != "supervisor":  # not a reading of the line: no score (its proposal is scored by the observer)
            ctx.scores.put(Score(call_id, body.turn, body.name, body.value, call.get("trace_id"), reason))
            agent = call["record"].active
            otel.observer_reading(body.name, body.value, agent, (((call.get("flow") or {}).get("studio") or {}).get("agents") or {}).get(agent, {}).get("version"))
        if ctx.on_signal:
            ctx.on_signal(call_id, body.name, body.value, seen[1] if seen else None)
        return {"seq": seq}

    return r
