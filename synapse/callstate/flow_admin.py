"""Publish-to-call: make call-state adopt a flows/ change now, and show what it serves. Staff token, no secrets."""
from fastapi import APIRouter, Depends

from synapse.callstate.ctx import Ctx
from synapse.callstate.staff_auth import staff_auth


def router(ctx: Ctx, flows) -> APIRouter:
    r = APIRouter(dependencies=[Depends(staff_auth(ctx))])

    @r.post("/staff/flows/reload")
    def reload():
        flows.reload_now()
        return flows.adopted()

    @r.get("/staff/flows/adopted")
    def adopted():
        return flows.adopted()

    return r
