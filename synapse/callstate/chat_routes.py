"""The worker's chat reads: a long-poll for the caller's messages and an ack of how far it has taken them. Uses only Ctx.

A chat call has no participant sid (the caller never joins the room), so these routes check the worker token only."""
import asyncio

from fastapi import APIRouter, Header, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field

from .ctx import Ctx


class AckBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    upto: int = Field(ge=0, le=2**62)


def router(ctx: Ctx) -> APIRouter:
    r = APIRouter()

    @r.get("/calls/{call_id}/chat/inbound")
    async def inbound(call_id: str, after: int = Query(0, ge=0, le=2**62), wait: float = Query(0, ge=0, le=25),
                      authorization: str = Header(""), _gate=ctx.gate("call.chat_read")):
        ctx.worker_call(call_id, authorization)
        read = lambda: asyncio.to_thread(ctx.store.inbound_after, call_id, after)
        if rows := await read() or not wait:
            return rows
        ev = asyncio.Event()
        me = (asyncio.get_running_loop(), ev)
        ctx.store.watch_inbound(call_id, me)  # registered before the re-read: an insert in between is not missed
        try:
            if not (rows := await read()):
                try:
                    await asyncio.wait_for(ev.wait(), wait)
                except asyncio.TimeoutError:
                    pass
                rows = await read()
        finally:
            ctx.store.unwatch_inbound(call_id, me)
        return rows

    @r.post("/calls/{call_id}/chat/inbound/ack", status_code=204)
    def ack(call_id: str, body: AckBody, authorization: str = Header(""), _gate=ctx.gate("call.chat_ack")):
        ctx.worker_call(call_id, authorization)
        with ctx.mutate(call_id) as call:
            if call["state"] == "ended":
                raise HTTPException(409, "call ended")
            # clamped to the newest stored message: an ack past it must not swallow a message that has not arrived
            call["chat_consumed"] = max(call.get("chat_consumed", 0), min(body.upto, ctx.store.last_inbound(call_id)))
        return Response(status_code=204)

    return r
