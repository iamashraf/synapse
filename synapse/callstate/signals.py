"""POST /calls/{call_id}/signals: the observer service's one write. A fixed (name, value) pair per turn and the observer's reason,
masked here as a transcript line is. Each post is its own row, so the call keeps its reading history; the alert reads the newest per name.

The route policy (P36) names the observer identity alone, so the route itself holds no credential."""
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from synapse.versioned import iso_z

from .ctx import Ctx
from .scores import Score
from .transcript import mask, tool_results

VALUES = {"sentiment": ("calm", "frustrated", "angry", "distressed"), "quality": ("ok", "weak"),
          "guard": ("none", "low", "medium", "high", "error")}


class SignalBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    turn: int = Field(ge=0)
    name: Literal["sentiment", "quality", "guard"]
    value: str
    reason: str = Field("", max_length=200)

    @model_validator(mode="after")
    def _enum(self):
        if self.value not in VALUES[self.name]:
            raise ValueError("value")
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
        [seq] = ctx.store.add_events([{"call_id": call_id, "trace_id": call.get("trace_id"), "at": at, "kind": "call.signal",
                               "data": {"name": body.name, "value": body.value, "turn": body.turn, "reason": reason, **tools}}])
        # the Langfuse score targets call-state's own record of the call, never an id the observer sends
        ctx.scores.put(Score(call_id, body.turn, body.name, body.value, call.get("trace_id"), reason))
        if ctx.on_signal:
            ctx.on_signal(call_id, body.name, body.value)
        return {"seq": seq}

    return r
