"""GET /staff/events: the staff event feed, paged by seq. Uses only Ctx."""
import sqlite3

from fastapi import APIRouter, Depends, HTTPException

from synapse.callstate.ctx import Ctx
from synapse.callstate.transcript import mask


def _int(raw: str | None, lo: int, hi: int | None = None) -> int | None:
    # Parsed by hand so a 422 never echoes the request (FastAPI's default body repeats the input).
    if raw is None:
        return None
    try:
        v = int(raw)
    except ValueError:
        raise HTTPException(422, "invalid query") from None
    if v < lo or (hi is not None and v > hi):
        raise HTTPException(422, "invalid query")
    return v


def router(ctx: Ctx) -> APIRouter:
    from synapse.callstate.staff_auth import staff_auth  # built by another session; imported late
    auth = staff_auth(ctx)
    r = APIRouter(dependencies=[Depends(auth)])

    @r.get("/staff/events")
    def events(after: str | None = None, limit: str = "200"):
        after_n, limit_n = _int(after, 0), _int(limit, 1, 500)
        try:
            with ctx.lock:  # one shared connection: the console and the observer poll this at once from threadpool threads
                if after_n is None:
                    return {"items": [], "next": ctx.store.last_seq(), "gap": False}
                rows, nxt, gap = ctx.store.events_after(after_n, limit_n)
        except sqlite3.Error:
            raise HTTPException(503, "state unavailable") from None
        items = [{"seq": e["seq"], "id": e["call_id"], "trace_id": e["trace_id"], "at": e["at"], "kind": e["kind"],
                  "data": {**e["data"], "text": mask(e["data"]["text"], [auth.token] if auth.token else [])}
                  if e["kind"] in ("call.transcript", "call.transcript_update", "call.transcript_partial") else e["data"]} for e in rows]  # shortcut: masks the staff token only, not per-call tokens; they are masked on write
        return {"items": items, "next": nxt, "gap": gap}

    return r
