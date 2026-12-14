"""GET /staff/events: the staff event feed, paged by seq. Uses only Ctx."""
import asyncio

from fastapi import APIRouter, Depends, HTTPException

from synapse.callstate.ctx import Ctx
from synapse.callstate.store import DB_ERRORS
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


MAX_WAIT = 10  # seconds a feed read may wait for a row


def router(ctx: Ctx) -> APIRouter:
    from synapse.callstate.staff_auth import staff_auth  # built by another session; imported late
    auth = staff_auth(ctx)
    r = APIRouter(dependencies=[Depends(auth)])

    def read(after_n, limit_n):
        try:
            with ctx.lock:  # one shared connection: the console and the observer poll this at once from threadpool threads
                return ctx.store.events_after(after_n, limit_n)
        except DB_ERRORS:
            raise HTTPException(503, "state unavailable") from None

    def roots_of(rows) -> dict:
        """(call id, trace id) -> the call's stored root span id, for a row of that same trace: the observer's span parent."""
        out = {}
        for cid in {e["call_id"] for e in rows}:
            try:
                t = ctx.stored_trace(cid) if ctx.stored_trace else None
            except DB_ERRORS:
                raise HTTPException(503, "state unavailable") from None
            if t and t[0] and t[1]:
                out[(cid, t[0])] = t[1]
        return out

    @r.get("/staff/events")
    async def events(after: str | None = None, limit: str = "200", wait: str = "0"):
        """`wait` (0 to 10 s): with no row after `after`, answer as soon as one is written, or empty after `wait`."""
        after_n, limit_n, wait_n = _int(after, 0), _int(limit, 1, 500), _int(wait, 0, MAX_WAIT)
        if after_n is None:
            def last():
                try:
                    with ctx.lock:
                        return ctx.store.last_seq()
                except DB_ERRORS:
                    raise HTTPException(503, "state unavailable") from None
            return {"items": [], "next": await asyncio.to_thread(last), "gap": False}
        rows, nxt, gap = await asyncio.to_thread(read, after_n, limit_n)
        if not rows and wait_n:
            ev = asyncio.Event()
            me = (asyncio.get_running_loop(), ev)
            ctx.store.watch_events(None, me)  # registered before the re-read: a row written in between is not missed
            try:
                rows, nxt, gap = await asyncio.to_thread(read, after_n, limit_n)
                if not rows:
                    try:
                        await asyncio.wait_for(ev.wait(), wait_n)
                    except asyncio.TimeoutError:
                        pass
                    rows, nxt, gap = await asyncio.to_thread(read, after_n, limit_n)
            finally:
                ctx.store.unwatch_events(None, me)
        roots = await asyncio.to_thread(roots_of, rows)
        items = [{"seq": e["seq"], "id": e["call_id"], "trace_id": e["trace_id"], "trace_span": roots.get((e["call_id"], e["trace_id"])),
                  "at": e["at"], "kind": e["kind"],
                  "data": {**e["data"], "text": mask(e["data"]["text"], [auth.token] if auth.token else [])}
                  if e["kind"] in ("call.transcript", "call.transcript_update", "call.transcript_partial") else e["data"]} for e in rows]  # shortcut: masks the staff token only, not per-call tokens; they are masked on write
        return {"items": items, "next": nxt, "gap": gap}

    return r
