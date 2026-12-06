"""Staff read of one call's state: no caller sid needed, nothing mutated, nothing secret or personal in the answer."""
from fastapi import APIRouter, Depends

from synapse.versioned import iso_z
from synapse.callstate.ctx import Ctx
from synapse.callstate.staff import ended_reason
from synapse.callstate.staff_auth import staff_auth

FLOW_KEYS = ("line", "flow", "version", "sha256", "step", "type", "deadline_in", "turns", "seq")


def router(ctx: Ctx) -> APIRouter:
    r = APIRouter()

    @r.get("/staff/calls/{call_id}/state", dependencies=[Depends(staff_auth(ctx))])
    def state(call_id: str):
        call = ctx.fresh(call_id)  # a snapshot; the lazy flow expiry inside fresh is the existing behaviour, this route adds no write
        rec, fv = call["record"], ctx.flow_view(call)
        return {"id": call["id"], "state": "ended" if call["state"] == "ended" else "live", "tier": rec.tier,
                "active_agent": rec.active, "hops": rec.hops, "customer_verified": call["customer_id"] is not None,
                "caller_joined": call.get("caller_joined"),  # null until the caller joins: the worker reports it on a voice call, the first accepted message on a chat
                "pending_action": "freeze_confirmation" if call.get("pending") else None,
                "handoff_pending": bool(call.get("pending_handoff")),
                "flow": {k: fv[k] for k in FLOW_KEYS} if fv else None,
                "trace_id": call.get("trace_id"), "ended_reason": ended_reason(call),
                "ended_at": iso_z(call.get("ended_at"))}

    return r
