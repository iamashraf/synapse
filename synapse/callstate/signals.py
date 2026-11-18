"""POST /calls/{call_id}/signals: the observer service's one write. A fixed (name, value) pair per turn; no text is accepted into the store.

The route policy (P36) names the observer identity alone, so the route itself holds no credential."""
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .ctx import Ctx

VALUES = {"sentiment": ("calm", "frustrated", "angry", "distressed"), "quality": ("ok", "weak"),
          "guard": ("none", "low", "medium", "high", "error")}


class SignalBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    turn: int = Field(ge=0)
    name: Literal["sentiment", "quality", "guard"]
    value: str
    reason: str = Field("", max_length=200)  # accepted so the client's field is not a 422; never stored

    @model_validator(mode="after")
    def _enum(self):
        if self.value not in VALUES[self.name]:
            raise ValueError("value")
        return self


def router(ctx: Ctx) -> APIRouter:
    r = APIRouter()

    @r.post("/calls/{call_id}/signals", status_code=204)
    def post_signal(call_id: str, body: SignalBody):
        call = ctx.fresh(call_id)  # 404 for an unknown call
        if call["state"] == "ended":
            raise HTTPException(409, "call ended")
        at = datetime.fromtimestamp(ctx.wall(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ctx.store.add_events([{"call_id": call_id, "trace_id": call.get("trace_id"), "at": at, "kind": "call.signal",
                               "data": {"name": body.name, "value": body.value, "turn": body.turn}, "replaces": "name"}])
        return Response(status_code=204)

    return r
