"""Staff read routes: the call list and one call's detail, masked, no room, customer, token or memory facts."""
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from synapse.versioned import iso_z
from synapse.callstate import hitl, overview as wall_row
from synapse.callstate.ctx import Ctx
from synapse.callstate.staff_auth import staff_auth
from synapse.callstate.store import CHANNELS, END_REASONS
from synapse.callstate.transcript import actors, grants_of, groundings, mask, turns, view
from synapse.sqlsafe import ident

PATH_LAST = 50


def ended_reason(call: dict) -> str | None:
    """A stored value outside the closed set (hand-written into the db) reads as null, never as text."""
    r = call.get("ended_reason")
    return r if r in END_REASONS else None


def _moves(call: dict) -> list[dict]:
    flow = call.get("flow")
    return [t for t in flow["trace"] if t["event"] != "spoken"] if flow else []


PARTIAL_TTL = 10  # seconds: a partial whose final never landed (queue full, a lost send, a crashed worker) leaves the view


def live(ctx: Ctx, call_id: str, secrets) -> dict:
    """The call's live state for a (re)connecting view: current partials (masked again, none older than PARTIAL_TTL) and
    who is speaking. Event rows only: none of it is on the record."""
    with ctx.lock:  # one shared connection
        rows = ctx.store.live_rows(call_id) if ctx.store is not None else []
    cutoff = iso_z(ctx.wall() - PARTIAL_TTL)
    partials = [{"who": d["who"], "seg": d["seg"], "rev": d["rev"], "text": mask(d["text"], secrets, final=False), "held": bool(d["held"])}
                for r in rows if r["kind"] == "call.transcript_partial" and r["at"] >= cutoff for d in [r["data"]]]
    speaking = {r["data"]["who"]: bool(r["data"]["on"]) for r in rows if r["kind"] == "call.speaking"}
    return {"partials": partials, "speaking": speaking}


def channel_of(call: dict) -> str:
    """A closed set: anything outside it is voice, so free text never reaches the surface."""
    return c if (c := call.get("channel")) in CHANNELS else "voice"


def readback(part: dict | None, fv: dict | None) -> str | None:
    """A confirm step's read-back: "playing" once its audio started, "heard" once it played to the end; None before
    that and on any other step. A cut-off read-back stays "playing" until the call leaves the step."""
    if not fv or fv["type"] != "confirm":
        return None
    if fv["effects_done"]:
        return "heard"
    return "playing" if part.get("started") == fv["seq"] else None


def _item(ctx: Ctx, call: dict) -> dict:
    flow, fv = call.get("flow"), ctx.flow_view(call)
    moves = _moves(call)
    step_type = fv["type"] if fv else None
    return {"id": call["id"], "channel": channel_of(call), "line": flow["line"] if flow else None, "flow": flow["name"] if flow else None,
            "version": flow["version"] if flow else None, "step": fv["step"] if fv else None, "step_type": step_type,
            "agent": call["record"].active if step_type == "agent" else None, "tier": call["record"].tier,
            "state": "ended" if call["state"] == "ended" else "live", "started_at": iso_z(call["created_at"]),
            "step_entered_at": iso_z(moves[-1]["at"] if moves else call["created_at"]) if flow else None,
            "trace_id": call.get("trace_id"), "readback": readback(flow, fv)}


def _ended_key(call: dict) -> float:
    if call.get("ended_at") is not None:
        return call["ended_at"]
    trace = call["flow"]["trace"] if call.get("flow") else []
    return trace[-1]["at"] if trace else call["created_at"]  # shortcut: a call without ended_at (older rows), last trace entry stands in


def memory_counts(rec) -> dict | None:
    """What memory gave this call, as counts only: recalled facts and earlier calls with an item left pending. None: nothing."""
    facts, open_items = getattr(rec, "recalled_facts", 0), getattr(rec, "recalled_open", 0)  # getattr: a test double has no counts
    return {"facts": facts, "open_items": open_items} if facts or open_items else None


def router(ctx: Ctx) -> APIRouter:
    auth = staff_auth(ctx)
    r = APIRouter(dependencies=[Depends(auth)])

    @r.get("/staff/bank/counts")
    def bank_counts():
        """Row counts only: no ids, names, PINs or card numbers."""
        q = lambda t: ctx.store.conn.execute(f"SELECT COUNT(*) FROM {ident(t, ('customers', 'cards'))}").fetchone()[0]  # noqa: E731
        return {"customers": q("customers"), "cards": q("cards")}

    @r.get("/staff/calls")
    def calls(state: Literal["live", "ended", "all"] = "live", limit: int = Query(50, ge=1, le=50), overview: bool = False):
        """overview: each call also carries its wall row (overview.py); the console asks only for a calls.watch viewer."""
        every = ctx.fresh_all()
        if state == "ended":
            picked = sorted((c for c in every if c["state"] == "ended"), key=_ended_key, reverse=True)
        else:
            picked = sorted((c for c in every if state == "all" or c["state"] != "ended"),
                            key=lambda c: c["created_at"], reverse=True)
        items = [_item(ctx, c) for c in picked[:limit]]
        if overview and ctx.store is not None:
            handled = {c["id"]: bool(ctx.call_handlers(c["id"])) if ctx.call_handlers else False for c in picked[:limit]}
            with ctx.lock:  # the shared connection: a threadpool reader must not interleave with another
                rows = {c["id"]: wall_row.read(ctx.store.conn, c, handled[c["id"]]) for c in picked[:limit]}
            items = [{**i, "overview": rows[i["id"]], "ended_at": iso_z(c.get("ended_at"))} for i, c in zip(items, picked)]
        return {"items": items}

    @r.get("/staff/calls/{call_id}/actions")
    def actions(call_id: str):
        ctx.fresh(call_id)  # 404 for an unknown call
        if ctx.call_actions is None:
            raise HTTPException(503, "not available")
        return ctx.call_actions(call_id)

    @r.get("/staff/calls/{call_id}/refusals")
    def call_refusals(call_id: str):
        ctx.fresh(call_id)  # 404 for an unknown call
        if ctx.call_refusals is None:
            raise HTTPException(503, "not available")
        return ctx.call_refusals(call_id)

    @r.get("/staff/calls/{call_id}/explain")
    def call_explain(call_id: str):
        ctx.fresh(call_id)  # 404 for an unknown call
        if ctx.call_explain is None:
            raise HTTPException(503, "not available")
        reviews = [{**r, "at": iso_z(r["at"])} for r in (hitl.feedback(ctx.store.conn, call_id) if ctx.store is not None else [])]
        grants = grants_of(ctx.fresh(call_id))
        return {**ctx.call_explain(call_id), "reviews": reviews, **({"grants": grants} if grants else {})}

    @r.get("/staff/refusals")
    def refusals(limit: int = Query(100, ge=1, le=500)):
        if ctx.refusals is None:
            raise HTTPException(503, "not available")
        return ctx.refusals(limit)

    @r.get("/staff/prompts/usage")
    def prompt_usage(call_id: str | None = Query(None, pattern=r"^[0-9a-f]{32}$")):
        if ctx.prompt_usage is None:
            raise HTTPException(503, "not available")
        return ctx.prompt_usage(call_id)

    @r.get("/staff/health/calls")
    def health_calls():
        if ctx.call_health is None:
            raise HTTPException(503, "not available")
        return ctx.call_health()

    @r.get("/staff/calls/{call_id}")
    def detail(call_id: str):
        call = ctx.fresh(call_id)
        flow, fv = call.get("flow"), ctx.flow_view(call)
        secrets = [t for t in (call.get("worker_token"), call.get("keypad_token"), auth.token) if t]
        return {**_item(ctx, call), "transcript": view(call.get("transcript") or [], secrets),
                "turns": turns(call.get("transcript") or []),  # per-turn timings, numbers only
                "actors": actors(call.get("transcript") or []),  # per agent line: the agent and pinned version that said it
                "grounding": groundings(call.get("transcript") or [], secrets),  # per agent line: what retrieval backed it, masked
                "path": [{"step": t["step"], "event": t["event"], "at": iso_z(t["at"])} for t in _moves(call)[-PATH_LAST:]],
                "graph_ref": {"flow": flow["name"], "version": flow["version"],  # a studio flow (its pin holds a version sha; a flows/ one may pin studio agents only) is read from the studio
                              "source": "studio" if (flow.get("studio") or {}).get("version_sha") else "flows"} if flow else None,
                "memory": memory_counts(call["record"]),
                "deadline_in": fv["deadline_in"] if fv else None, "ended_reason": ended_reason(call),
                "ended_at": iso_z(call.get("ended_at")),
                "owner": ctx.call_owner(call_id) if ctx.call_owner else None,  # internal: the console checks it and drops it
                # internal, for the separation of duties: everyone who ever owned a row of this call; the console checks and drops it
                "handled_by": ctx.call_handlers(call_id) if ctx.call_handlers else [],
                # internal, for the console's live view: the offered agent and the holder; the console checks it and drops it
                "live_readers": ctx.call_live_readers(call_id) if ctx.call_live_readers else [],
                **live(ctx, call_id, secrets)}

    return r
