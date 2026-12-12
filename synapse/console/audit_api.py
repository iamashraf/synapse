"""Read-only audit log for supervisor and superuser (audit.read): the console's audit rows, the tools HMAC chain and
call-state's refused verification attempts.

Reuses the tools trail readers (tools_api.tail_rows, _chain_iter) and synapse.audit.verify. Rows are a whitelist of
code-like fields, every value runs through the house masker, and a chain that fails verification is never shown.
call-state being down or slow hides only its refusal rows (`refusals: "unavailable"`), never the page.
"""
import asyncio
import json
import logging
import re
import time
from pathlib import Path

from fastapi import APIRouter, Depends, Query, Request

from synapse.ids import HEX32 as CALL_ID
from synapse.audit.keys import KeyRing
from synapse.audit.verify import chain_dirs, verify_dir
from synapse.guard import mask_display

from .auth import Subject, audit_off, require
from .authz import permissions
from .callstate_client import CallStateDown
from .calls_api import REFUSAL_ACTIONS, CallsConfig
from .errors import ApiError
from .throttle import RateLimit
from .tools_api import TRAIL_FIELDS, ToolsConfig, _chain_iter, tail_cut, tail_rows
from .users_api import sees

MAX_ROWS = 20000
STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z")
ACTOR = re.compile(r"[a-z][a-z0-9_-]{0,31}")
FIELDS = ("ts", "actor", "action", "resource", "outcome", "reason", "call_id")
if not set(TRAIL_FIELDS) < set(FIELDS):
    raise RuntimeError("TRAIL_FIELDS must be a proper subset of FIELDS")
HEX6 = re.compile(r"[0-9a-f]{6}")
REFUSALS_LIMIT, REFUSALS_TIMEOUT = 500, 3.0
log = logging.getLogger("synapse.console")


def _clean(row: dict, calls: bool = False) -> dict:
    """`calls`: the viewer may open any call (calls.watch), so a 32-hex call_id is shown as is. The masker turns it into
    [token], and a fault row (turn.model first_token_deadline) then points at nothing."""
    out = {}
    for k in FIELDS:
        v = row.get(k)
        if v is None:
            out[k] = None
        elif k == "ts":
            out[k] = v if isinstance(v, str) and STAMP.fullmatch(v) else mask_display(str(v))
        elif k == "call_id" and calls and isinstance(v, str) and CALL_ID.fullmatch(v):
            out[k] = v
        elif k == "actor":
            out[k] = str(v) if (isinstance(v, int) and not isinstance(v, bool)) or (isinstance(v, str) and ACTOR.fullmatch(v)) else mask_display(str(v))
        else:
            out[k] = mask_display(str(v))
    return out


def _refusal_row(i) -> dict | None:
    """One call-state refusal as an audit row, or None when it is not exactly what the console expects."""
    if not (isinstance(i, dict) and i.get("action") in REFUSAL_ACTIONS and i.get("outcome") == "refused"
            and isinstance(i.get("call_ref"), str) and HEX6.fullmatch(i["call_ref"])):
        return None
    at = i.get("at")
    return {"ts": at if isinstance(at, str) and STAMP.fullmatch(at) else None, "actor": "callstate", "action": i["action"], "resource": "call:~" + i["call_ref"],
            "outcome": "refused", "reason": None, "call_id": None}


async def _refusals(calls: CallsConfig) -> tuple[list[dict], str]:
    if calls.client is None:
        return [], "off"
    try:
        items = (await asyncio.wait_for(calls.client.refusals(REFUSALS_LIMIT), REFUSALS_TIMEOUT))["items"]
        if not isinstance(items, list):
            raise TypeError("items")
    except (CallStateDown, TimeoutError, TypeError, KeyError) as e:
        log.warning(json.dumps({"event": "audit_refusals_unavailable", "error_type": type(e).__name__}))
        return [], "unavailable"
    return [{**_clean(x), "resource": x["resource"]} for x in map(_refusal_row, items) if x], "ok"


def build_router(cfg: ToolsConfig, calls: CallsConfig) -> APIRouter:
    r = APIRouter(prefix="/api")
    list_reads, verify_reads = RateLimit(time.time, limit=30), RateLimit(time.time, limit=10)  # per session: each read walks the trail files

    async def limited(request: Request, who: Subject, limiter: RateLimit, action: str) -> None:
        if not limiter.allow(who.sid):
            await audit_off(request.app.state.ctx, who.user.staff_id, action, request.url.path, "denied", "rate_limit")
            raise ApiError(429, "rate_limited", "Too many requests. Try again in a minute.", headers={"Retry-After": "60"})

    def local_rows(calls: bool, call_id: str | None = None) -> tuple[list[dict], str]:
        """The file tail and the chain verify: blocking reads, run off the event loop. `call_id` keeps one call's rows, matched
        on the stored id before masking, so a viewer who sees ids masked can still narrow to a call whose id they hold."""
        mine = (lambda x: x.get("call_id") == call_id) if call_id else (lambda x: True)
        rows = [_clean(x, calls) for x in tail_rows(cfg.audit_files) if mine(x)]
        chain = "off"
        if cfg.audit_chain:
            try:
                rows += [_clean({**i, "resource": res}, calls) for res, i in _chain_iter(*cfg.audit_chain) if mine(i)]
                chain = "ok"
            except ApiError as e:
                chain = "broken" if e.code == "audit_chain_broken" else "unreadable"
        return rows, chain

    @r.get("/audit")
    async def audit_list(request: Request, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0, le=10000),
                   actor: str | None = Query(None, max_length=40), action: str | None = Query(None, max_length=80),
                   outcome: str | None = Query(None, max_length=20), resource: str | None = Query(None, max_length=80),
                   call_id: str | None = Query(None, pattern=r"^[0-9a-f]{32}$"),
                   who: Subject = Depends(require("audit.read"))):
        """Newest first. `chain` says what happened to the tools chain: ok, off, broken or unreadable (its rows are left out unless ok).
        `refusals` says the same for call-state's refused verification attempts: ok, off or unavailable.
        `truncated` is true when older rows exist that this page cannot show (a long file read from its tail, or the row cap)."""
        await limited(request, who, list_reads, "audit.read")
        (rows, chain), (more, refusals) = await asyncio.gather(asyncio.to_thread(local_rows, "calls.watch" in permissions(who.user.all_roles), call_id),
                                                               _refusals(calls))
        rows += [] if call_id else more  # a refusal row names its call by a short hash only: it never matches a call id
        # staff names only, of users the viewer may see. A console row's actor is a staff id; rows stored before that
        # (numeric user id) are still named, and found by the staff id, so the id key stays for them only.
        ctx = request.app.state.ctx

        def visible_names() -> dict[str, str]:
            return {k: mask_display(u.name) for u, _, _ in ctx.users.all() if sees(ctx, who.user, u) for k in (str(u.id), u.staff_id) if k}
        names = await asyncio.to_thread(visible_names)
        staff = await asyncio.to_thread(lambda: {str(u.id): u.staff_id for u, _, _ in ctx.users.all() if u.staff_id})
        rows = [{**x, "actor_name": names.get(x["actor"])} for x in rows]
        want = {"action": action, "outcome": outcome, "resource": resource}
        rows = [x for x in rows if all(v is None or x[k] == v for k, v in want.items())
                and (actor is None or actor in (x["actor"], x["actor_name"], staff.get(x["actor"]) if x["actor_name"] else None))]
        rows.sort(key=lambda x: x["ts"] or "", reverse=True)
        truncated = len(rows) > MAX_ROWS or tail_cut(cfg.audit_files)
        rows = rows[:MAX_ROWS]
        return {"items": rows[offset:offset + limit], "total": len(rows), "limit": limit, "offset": offset, "chain": chain,
                "refusals": refusals, "truncated": truncated}

    @r.get("/audit/verify")
    async def audit_verify(request: Request, who: Subject = Depends(require("audit.read"))):
        """Verifies every worker chain directory. A broken chain is a 200 with status "broken" and the error code, never the rows."""
        await limited(request, who, verify_reads, "audit.read")
        return await asyncio.to_thread(verify_all)

    def verify_all() -> dict:
        if not cfg.audit_chain:
            return {"status": "not_configured", "segments": 0, "rows": 0, "code": None}
        root, keys = cfg.audit_chain
        try:
            ring = KeyRing(keys)
            try:
                Path(root).stat()
                dirs = chain_dirs(Path(root))
            except FileNotFoundError:
                dirs = []
            reps = [verify_dir(d, ring, tolerate_tail=True) for d in dirs]
        except (ValueError, OSError):
            raise ApiError(503, "audit_chain_unreadable", "The audit chain cannot be read.") from None
        if not reps:
            return {"status": "empty", "segments": 0, "rows": 0, "code": None}
        bad = next((x for x in reps if not x.ok), None)
        return {"status": "broken" if bad else "verified", "segments": sum(x.segments for x in reps), "rows": sum(x.rows for x in reps),
                "code": bad.error.code if bad and bad.error else None}

    return r
