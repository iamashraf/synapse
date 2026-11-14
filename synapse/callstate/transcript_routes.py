from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Path, Response
from pydantic import BaseModel, ConfigDict, Field

from .ctx import Ctx
from .transcript import add_line, mark_truncated


class LineBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    who: Literal["caller", "agent"]
    text: str = Field(max_length=2000)  # masked first, then cut to MAX_TEXT: a number split by the cut cannot leak
    seq: int = Field(ge=0)


def router(ctx: Ctx) -> APIRouter:
    r = APIRouter()

    @r.post("/calls/{call_id}/transcript", status_code=204)
    def transcript(call_id: str, body: LineBody, authorization: str = Header(""), x_caller_sid: str = Header(""),
                   _gate=ctx.gate("call.transcript_write")):
        ctx.worker_call(call_id, authorization)
        with ctx.mutate(call_id) as call:
            ctx.check_caller(call, x_caller_sid)
            if call["state"] == "ended":
                raise HTTPException(409, "call ended")
            at = datetime.fromtimestamp(ctx.wall(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            add_line(call.setdefault("transcript", []), body.who, body.text, body.seq, at,
                     secrets=(call.get("keypad_token", ""), call.get("worker_token", "")))
        return Response(status_code=204)  # events are written by create_app's mutate, which diffs the list

    @r.post("/calls/{call_id}/transcript/{seq}/cut", status_code=204)
    def cut(call_id: str, seq: int = Path(ge=0), authorization: str = Header("")):
        ctx.worker_call(call_id, authorization)
        with ctx.mutate(call_id) as call:
            if call["state"] == "ended":
                raise HTTPException(409, "call ended")
            lines = call.get("transcript") or []
            if not any(l["seq"] == seq for l in lines):
                raise HTTPException(404, "no such line")
            mark_truncated(lines, seq)  # already cut: nothing changes, so no event and no write
        return Response(status_code=204)  # the event comes from create_app's mutate diff; no audit row

    return r
