"""Publish-to-call: make call-state adopt a flows/ change now, and show what it serves. Staff token, no secrets."""
from fastapi import APIRouter, Depends

from synapse.callstate.ctx import Ctx
from synapse.callstate.staff_auth import staff_auth


def router(ctx: Ctx, flows, studio, record) -> APIRouter:  # record(outcome, reason): one flow_store audit row
    r = APIRouter(dependencies=[Depends(staff_auth(ctx))])

    def served() -> dict:  # studio_shadowed: line -> why flows/ takes its callers (StudioSnapshot.shadowed)
        return {**flows.adopted(), "studio_shadowed": studio.shadowed()}

    @r.post("/staff/flows/reload")
    def reload():
        flows.reload_now()
        now = served()
        record("reloaded", (now["set_sha"] or "")[:12])  # one row per call, even when nothing changed
        return now

    @r.get("/staff/flows/adopted")
    def adopted():
        return served()

    return r
