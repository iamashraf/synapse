"""Quality reviews: GET /api/reviews, GET /api/reviews/{cid}, PUT /api/reviews/{cid}/score (supervisor and admin).

Rows come from ended calls in call-state. Every string that leaves goes through the calls models (masked) and then
this module's own models, so no raw transcript text and no unmasked comment leaves. The call's summary is its masked
transcript only; verdict is null (no check ran), flags empty, quality_verdict null.
A score is kept in the console store with the actor and time; `version` is optimistic concurrency (409 when stale).
"""
import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from synapse.ids import STAFF_ID

from . import masking, store
from .auth import Subject, audit_off, require
from .authz import authorize
from .callstate_client import CallStateDown, NotConfigured, Refused
from .calls_api import ACTIONS, CALL_ID, ActionName, ActionOutcome, CallDetail, CallsConfig, Id, Name, Stamp, _cause, _down, _trace, trace_link
from .errors import ApiError
from .masking import Masked, mask_capped, safe
from .names import visible

log = logging.getLogger("synapse.console")
ITEMS = ("verification", "policy", "grounding", "progress", "tone")
Item = Literal["verification", "policy", "grounding", "progress", "tone"]
Result = Literal["yes", "partly", "no"]
COMMENT_MAX = 500
Label = safe(r"Call [0-9a-f]{8}")
Reason = safe(r"own_call|role", lenient=True)
Url = safe(r"https?://[^\s?#]+", lenient=True)
Code = safe(r"[a-z][a-z0-9_]{0,39}")
Person = safe(r".{1,64}", lenient=True, mask=True)


class Card(BaseModel):
    item: Item
    score: Result | None
    comment: Masked


class Saved(BaseModel):
    scorecard: list[Card]
    scored_by: Person = None
    scored_at: Stamp = None
    version: int


class Row(BaseModel):
    call_id: Id
    caller_label: Label
    line: Name
    ended_at: Stamp
    verdict: Literal["ok", "flagged"] | None = None
    flags: list[Item]
    review_state: Literal["unreviewed", "reviewed"]
    reviewed_by: Person = None


class RowList(BaseModel):
    reviews: list[Row]


class Turn(BaseModel):
    at: int
    who: Literal["caller", "agent", "system", "person"]
    text: Masked


class ReviewAction(BaseModel):
    tool: ActionName
    at: int
    outcome: ActionOutcome


class Review(Saved):
    call_id: Id
    caller_label: Label
    line: Name
    started_at: Stamp
    ended_at: Stamp
    transcript: list[Turn]
    timings: dict[Code, int]
    signals: list[None]
    actions: list[ReviewAction]
    quality_verdict: None = None
    trace_url: Url = None
    can_score: bool
    can_score_reason: Reason = None


masking.check_models([RowList, Review, Saved])


class ScoreIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    item: Item
    score: Result
    comment: str = Field(max_length=COMMENT_MAX)


class ScoreBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected_version: int = Field(ge=0, le=2 ** 31 - 1)
    scores: list[ScoreIn] = Field(min_length=len(ITEMS), max_length=len(ITEMS))


def _stamp(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{int(t * 1000) % 1000:03d}Z"


def _secs(start: str | None, at: str | None) -> int:
    try:
        f = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00"))  # noqa: E731
        return max(0, int((f(at) - f(start)).total_seconds()))
    except (AttributeError, ValueError):
        return 0


def _stamp_ok(v) -> str | None:
    """A call-state timestamp only when it has the RFC 3339 UTC shape (else None: the caller falls back)."""
    return v if isinstance(v, str) and masking.FORMATS["at"].fullmatch(v) else None


def _person(ctx, me, scored_by: str | None) -> str | None:
    """A stored staff id as that user's name when the viewer may see them, else the id."""
    return visible(ctx, me, [scored_by]).get(scored_by, scored_by) if scored_by else None


def _empty() -> list[dict]:
    return [{"item": i, "score": None, "comment": ""} for i in ITEMS]


def build_router(calls: CallsConfig, db: Path, clock=time.time) -> APIRouter:
    r = APIRouter(prefix="/api")
    client = calls.client

    def saved_of(cid: str, ctx, me) -> dict:
        with store.read(db) as c:
            row = c.execute("SELECT scorecard, scored_by, scored_at, version FROM review_scores WHERE call_id=?", (cid,)).fetchone()
        if row is None:
            return {"scorecard": _empty(), "scored_by": None, "scored_at": None, "version": 0}
        return {"scorecard": json.loads(row[0]), "scored_by": _person(ctx, me, row[1]), "scored_at": _stamp(row[2]), "version": row[3]}

    async def ended_call(request: Request, who: Subject, cid: str, action: str) -> dict:
        """The validated (masked) detail of an ended call; 404 when it is missing or still live."""
        if client is None:
            raise await asyncio.to_thread(_down, request, who, cid, "missing", action)
        try:
            with _trace(request):
                row = await client.get_call(cid)
            if row is None or row.get("state") != "ended":
                raise ApiError(404, "not_found", "Nothing was found here.")
            d = CallDetail.model_validate({**row, "can": [], "trace_ref": None, "transcript": [{**t, "flag": None} for t in row.get("transcript", [])]},
                                          context={"call_id": cid}).model_dump()
            d["ended_at"] = _stamp_ok(row.get("ended_at")) or d["step_entered_at"] or d["started_at"]
            h = row.get("handled_by")
            # refuse on a match: a list holding anything but staff ids is a form this check cannot compare, so it is unknown (fails closed)
            d["handled"] = who.user.staff_id in h if isinstance(h, list) and all(isinstance(x, str) and STAFF_ID.fullmatch(x) for x in h) else None
            return d
        except (CallStateDown, ValidationError, TypeError, AttributeError) as e:
            log.warning(json.dumps({"event": "reviews_upstream_failed", "call_id": cid, "error_type": type(e).__name__}))
            raise await asyncio.to_thread(_down, request, who, cid, _cause(e), action) from None

    @r.get("/reviews")
    async def list_reviews(request: Request, state: Literal["unreviewed", "reviewed", "all"] = "unreviewed",
                           who: Subject = Depends(require("reviews.read"))):
        if client is None:
            raise await asyncio.to_thread(_down, request, who, None, "missing", "reviews.read")
        try:
            with _trace(request):
                found = await client.list_calls("ended", 50)
            ids = [x["id"] for x in found if isinstance(x.get("id"), str) and CALL_ID.fullmatch(x["id"])]  # at most 50: well under SQLite's variable cap
            with store.read(db) as c:
                by = dict(c.execute(f"SELECT call_id, scored_by FROM review_scores WHERE call_id IN ({','.join('?' * len(ids))})", ids).fetchall())
            rows = []
            for x in found:
                cid = x.get("id")
                if not isinstance(cid, str) or not CALL_ID.fullmatch(cid):
                    continue
                done = by.get(cid)
                rows.append({"call_id": cid, "caller_label": f"Call {cid[-8:]}", "line": x.get("line") or "unknown",
                             "ended_at": _stamp_ok(x.get("ended_at")) or x.get("step_entered_at") or x.get("started_at"),
                             "verdict": None, "flags": [], "review_state": "unreviewed" if done is None else "reviewed",
                             "reviewed_by": _person(request.app.state.ctx, who.user, done)})
            rows = [x for x in rows if state == "all" or x["review_state"] == state]
            return RowList.model_validate({"reviews": rows}).model_dump()
        except (CallStateDown, ValidationError, TypeError) as e:
            log.warning(json.dumps({"event": "reviews_upstream_failed", "error_type": type(e).__name__}))
            raise await asyncio.to_thread(_down, request, who, None, _cause(e), "reviews.read") from None

    @r.get("/reviews/{cid}")
    async def get_review(cid: str, request: Request, who: Subject = Depends(require("reviews.read"))):
        if not CALL_ID.fullmatch(cid):
            raise ApiError(404, "not_found", "Nothing was found here.")
        d = await ended_call(request, who, cid, "reviews.read")
        await audit_off(request.app.state.ctx, who.user.staff_id, "reviews.read", f"review:{cid}", "success", "ok", call_id=cid, role=",".join(who.user.all_roles))
        role = authorize(who.user, "reviews.score").allowed
        can = role and d["handled"] is False  # separation of duties: someone else scores a call you handled
        acts = []
        if authorize(who.user, "calls.watch").allowed:
            try:
                with _trace(request):
                    got = await client.call_actions(cid)
                acts = [{"tool": i["action"], "at": _secs(d["started_at"], i.get("at")), "outcome": i["outcome"]}
                        for i in (got or {}).get("items", []) if isinstance(i, dict) and i.get("action") in ACTIONS and i.get("outcome") in ("done", "refused")]
            except (CallStateDown, TypeError, AttributeError):
                log.warning(json.dumps({"event": "reviews_actions_failed", "call_id": cid}))
        out = {"call_id": cid, "caller_label": f"Call {cid[-8:]}", "line": d["line"] or "unknown", "started_at": d["started_at"], "ended_at": d["ended_at"],
               "transcript": [{"at": _secs(d["started_at"], t["at"]), "who": t["who"], "text": t["text"]} for t in d["transcript"]],
               "timings": {}, "signals": [], "actions": acts, "quality_verdict": None, "trace_url": trace_link(who.user, d["trace_id"]),
               **saved_of(cid, request.app.state.ctx, who.user), "can_score": can, "can_score_reason": None if can else "role" if not role else "own_call"}
        return Review.model_validate(out).model_dump()

    @r.put("/reviews/{cid}/score")
    async def put_score(cid: str, body: ScoreBody, request: Request, who: Subject = Depends(require("reviews.score"))):
        ctx, res = request.app.state.ctx, f"review:{cid}"
        if not CALL_ID.fullmatch(cid):
            raise ApiError(404, "not_found", "Nothing was found here.")
        if sorted(s.item for s in body.scores) != sorted(ITEMS):
            raise ApiError(422, "invalid_request", "Score each of the five items once.")
        handled = (await ended_call(request, who, cid, "reviews.score"))["handled"]
        if handled is None:  # call-state did not say who handled it (an older one): fail closed as a down, not as a refusal
            raise await asyncio.to_thread(_down, request, who, cid, "down", "reviews.score")
        if handled:
            await audit_off(ctx, who.user.staff_id, "reviews.score", res, "refused", "own_call_score", call_id=cid, role=",".join(who.user.all_roles))
            raise ApiError(403, "own_call", "You handled this call, so someone else must score it.")
        card = [{"item": s.item, "score": s.score, "comment": mask_capped(s.comment.strip())} for s in sorted(body.scores, key=lambda s: ITEMS.index(s.item))]
        await audit_off(ctx, who.user.staff_id, "reviews.score", res, "attempt", "ok", call_id=cid, role=",".join(who.user.all_roles))
        now = clock()
        with store.tx(db) as c:
            row = c.execute("SELECT version FROM review_scores WHERE call_id=?", (cid,)).fetchone()
            if (row[0] if row else 0) != body.expected_version:
                stale = True
            else:
                stale = False
                c.execute("INSERT INTO review_scores(call_id, scorecard, scored_by, scored_at, version) VALUES(?,?,?,?,?) "
                          "ON CONFLICT(call_id) DO UPDATE SET scorecard=excluded.scorecard, scored_by=excluded.scored_by, "
                          "scored_at=excluded.scored_at, version=excluded.version",
                          (cid, json.dumps(card), who.user.staff_id, now, body.expected_version + 1))
        if stale:
            await audit_off(ctx, who.user.staff_id, "reviews.score", res, "refused", "stale_base", call_id=cid, role=",".join(who.user.all_roles))
            raise ApiError(409, "conflict", "Someone else scored this call first. Reload it.")
        await audit_off(ctx, who.user.staff_id, "reviews.score", res, "success", "ok", call_id=cid, role=",".join(who.user.all_roles))
        try:  # the closed answers and the revision go to Langfuse through call-state's score sink; a failure never undoes or fails the save
            await client.desk("POST", f"/staff/calls/{cid}/review-scores", who.user.staff_id,
                              {"scores": {s["item"]: s["score"] for s in card}, "revision": body.expected_version + 1}, ",".join(sorted(who.user.all_roles)))
        except (CallStateDown, NotConfigured, Refused) as e:
            log.warning(json.dumps({"event": "review_scores_forward_failed", "call_id": cid, "error_type": type(e).__name__}))
        return Saved.model_validate(saved_of(cid, ctx, who.user)).model_dump()

    return r

