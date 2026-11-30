"""Knowledge answers for supervisors: GET /api/answers, GET /api/answers/{answer_id} (answer.read) and
POST /api/answers/{answer_id}/review (answer.review).

The reads use the read bearer. The rows come from the knowledge service's answer log over mutual TLS as the console identity (the service allows
only that identity). Every string leaves through the models below, masked again, and a key the models do not name is dropped.
The detail read writes one audit row (answer:<id>, no body); the list writes none. Any upstream failure is one fixed 503.
The review goes through a separate client with the write bearer. The reviewer is the signed-in user, never the body. The note
goes upstream only (stored masked there): never echoed, logged or put in the audit row, which holds an attempt row and a result row.
"""
import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from synapse.tracing import inject_headers
from . import masking
from .auth import Subject, audit, require
from .authz import permissions
from .calls_api import Id, Name, Stamp, TraceId, _trace
from .errors import ApiError
from .masking import Masked, safe
from .names import approver_name
from .throttle import RateLimit

log = logging.getLogger("synapse.console")
LIST_CAP = 100   # the knowledge service's cap; a larger limit here is a 422 before any upstream call
ANSWER_ID = re.compile(r"[0-9a-f]{32}")
CALL_ID = r"^[A-Za-z0-9_-]{1,64}$"
MAX_BODY = 512 * 1024
PassageId = safe(r"[A-Za-z0-9_.:#-]{1,120}")
Tag = safe(r"[a-z]{2,20}")
Status = safe(r"[a-z][a-z_]{0,19}")
CallId = safe(r"[A-Za-z0-9_-]{1,64}")
Check = Literal["pass", "fail", "not_run"]
DOWN = ("dependency_down", "Answers are not available right now.")
UNKNOWN = "The service did not answer in time. Check the answer before trying again."
NOT_SAVED = ("dependency_down", "Nothing was changed.")


@dataclass(frozen=True)
class AnswersConfig:
    client: httpx.AsyncClient | None = None   # to the knowledge service (base URL set); None: not configured, the routes answer 503
    writer: httpx.AsyncClient | None = None   # the same service with the write bearer, for reviews only; None: the review answers 503


class Review(BaseModel):
    verdict: Literal["correct", "incorrect"]
    reviewed_at: Stamp = None


class ReviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    verdict: Literal["correct", "incorrect"]
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""   # counted after the strip


class Reviewed(BaseModel):
    answer_id: Id
    review: Review


class Item(BaseModel):
    answer_id: Id
    call_id: CallId
    created_at: Stamp = None
    agent: Name = None
    question: Masked
    status: Status
    gate_score: float | None = Field(None, ge=0, le=1)
    cited: list[PassageId] = Field(max_length=6)
    tags: list[Tag] = Field(max_length=10)
    review: Review | None = None


class Passage(BaseModel):
    passage_id: PassageId
    n: int = Field(ge=1, le=99)
    document: Masked
    tags: list[Tag] | None = None


class Detail(Item):
    trace_id: TraceId = None   # an id only (null when the worker had none): no link, no token
    spoken: Masked
    failures: list[Masked] = Field(max_length=10)
    checks: dict[Literal["citation", "figures", "advice", "currency"], Check]
    passages: list[Passage] = Field(max_length=6)


class ItemList(BaseModel):
    answers: list[Item] = Field(max_length=LIST_CAP)


MissReason = Literal["not_in_corpus", "failed_check", "partial", "low_grounding", "reviewed_incorrect"]


class MissRow(BaseModel):
    answer_id: Id
    agent: Name = None
    reason: MissReason
    sub: Literal["uncited", "figures", "advice", "currency", "other"] | None = None
    tags: list[Tag] = Field(max_length=10)
    gate_score: float | None = Field(None, ge=0, le=1)
    created_at: Stamp = None
    question: Masked | None = None   # dropped unless the viewer also holds answer.read
    repeats: int = Field(ge=1)


class Misses(BaseModel):
    days: int = Field(ge=1, le=90)
    total: int = Field(ge=0)
    by_reason: dict[MissReason, int]
    by_tag: dict[Tag, int]
    rows: list[MissRow] = Field(max_length=LIST_CAP)


masking.check_models([ItemList, Detail, Reviewed, Misses])


def build_router(cfg: AnswersConfig) -> APIRouter:
    r = APIRouter(prefix="/api")
    limiter = RateLimit(time.time, limit=10)   # reviews: 10 a minute per session (under the app-wide 30, so this one answers)

    async def fetch(request: Request, path: str, params: dict | None = None) -> httpx.Response:
        """The upstream answer, or one fixed 503 for anything that is not a plain 200 or 404 (no upstream text travels on)."""
        if cfg.client is None:
            raise ApiError(503, "not_configured", "Answers are not configured on this server.")
        try:
            with _trace(request):
                resp = await cfg.client.get(path, params=params, headers=inject_headers({}))
        except httpx.HTTPError as e:
            log.warning(json.dumps({"event": "answer_upstream_failed", "error_type": type(e).__name__}))
            raise ApiError(503, *DOWN) from None
        if resp.status_code not in (200, 404) or len(resp.content) > MAX_BODY:
            log.warning(json.dumps({"event": "answer_upstream_failed", "status": resp.status_code}))
            raise ApiError(503, *DOWN)
        return resp

    def parse(model, resp: httpx.Response):
        try:
            return model.model_validate(resp.json()).model_dump()
        except (ValueError, ValidationError):
            log.warning(json.dumps({"event": "answer_upstream_failed", "error_type": "shape"}))
            raise ApiError(503, *DOWN) from None

    @r.get("/answers")
    async def list_answers(request: Request, call_id: Annotated[str | None, Query(pattern=CALL_ID)] = None, unreviewed: bool = False,
                           limit: Annotated[int, Query(ge=1, le=LIST_CAP)] = 50, _: Subject = Depends(require("answer.read"))):
        params = {"limit": limit, "unreviewed": str(unreviewed).lower(), **({"call_id": call_id} if call_id else {})}
        resp = await fetch(request, "/answers", params)
        if resp.status_code != 200:
            raise ApiError(503, *DOWN)
        return parse(ItemList, resp)

    @r.get("/insights/knowledge-misses")
    async def knowledge_misses(request: Request, agent: Annotated[str | None, Query(pattern=r"^[a-z][a-z0-9_]{0,39}$")] = None,
                               reason: MissReason | None = None, who: Subject = Depends(require("insights.read"))):
        """The last 14 days of answers that missed: counts by reason and tag, newest rows. The masked question text is
        dropped for a viewer without answer.read (a flow designer sees counts, reasons and tags only). Reads write no audit row."""
        resp = await fetch(request, "/answers/misses", {k: v for k, v in (("agent", agent), ("reason", reason)) if v})
        if resp.status_code != 200:
            raise ApiError(503, *DOWN)
        out = parse(Misses, resp)
        if "answer.read" not in permissions(who.user.all_roles):
            out["rows"] = [r | {"question": None} for r in out["rows"]]
        return out

    @r.get("/answers/{answer_id}")
    async def get_answer(answer_id: str, request: Request, who: Subject = Depends(require("answer.read"))):
        if not ANSWER_ID.fullmatch(answer_id):
            raise ApiError(404, "not_found", "Nothing was found here.")
        resp = await fetch(request, f"/answers/{answer_id}")
        if resp.status_code == 404:
            raise ApiError(404, "not_found", "Nothing was found here.")
        out = parse(Detail, resp)
        if out["answer_id"] != answer_id:   # the service answered for another record: never show it
            raise ApiError(503, *DOWN)
        audit(request.app.state.ctx, who.user.id, "answer.read", f"answer:{answer_id}", "success", "ok")   # a failed write is a 503 and nothing is returned
        return out

    async def write(request: Request, path: str, body: dict) -> httpx.Response:
        """The upstream answer to a review (200 or 404), or a fixed 503: outcome_unknown on a timeout, else not saved."""
        try:
            with _trace(request):
                resp = await cfg.writer.post(path, json=body, headers=inject_headers({}))
        except httpx.HTTPError as e:
            log.warning(json.dumps({"event": "answer_upstream_failed", "error_type": type(e).__name__}))
            if isinstance(e, httpx.TimeoutException):   # the service may have saved it after we gave up
                raise ApiError(503, "outcome_unknown", UNKNOWN) from None
            raise ApiError(503, *NOT_SAVED) from None
        if resp.status_code not in (200, 404):
            log.warning(json.dumps({"event": "answer_upstream_failed", "status": resp.status_code}))
            raise ApiError(503, *NOT_SAVED)
        return resp

    def saved(resp: httpx.Response, answer_id: str) -> dict:
        """A 200's body; one that is too big, malformed or for another record is outcome_unknown (the review is probably stored)."""
        try:
            out = Reviewed.model_validate(resp.json()).model_dump() if len(resp.content) <= MAX_BODY else None
        except (ValueError, ValidationError):
            out = None
        if out is None or out["answer_id"] != answer_id:
            log.warning(json.dumps({"event": "answer_upstream_failed", "error_type": "shape"}))
            raise ApiError(503, "outcome_unknown", UNKNOWN)
        return out

    @r.post("/answers/{answer_id}/review")
    async def review_answer(answer_id: str, body: ReviewIn, request: Request, who: Subject = Depends(require("answer.review"))):
        if not ANSWER_ID.fullmatch(answer_id):
            raise ApiError(404, "not_found", "Nothing was found here.")
        if cfg.writer is None:
            raise ApiError(503, "not_configured", "Reviews are not configured on this server.")
        ctx, res = request.app.state.ctx, f"answer:{answer_id}"
        if not limiter.allow(who.sid):
            audit(ctx, who.user.id, "answer.review", res, "denied", "rate_limit")
            raise ApiError(429, "rate_limited", "Too many reviews. Try again in a minute.", headers={"Retry-After": "60"})
        audit(ctx, who.user.id, "answer.review", res, "attempt", "ok")
        try:
            resp = await write(request, f"/answers/{answer_id}/review",
                               {"verdict": body.verdict, "reviewer": approver_name(who.user), "note": body.note})
            out = saved(resp, answer_id) if resp.status_code == 200 else None
        except ApiError as e:
            audit(ctx, who.user.id, "answer.review", res, "failure", "outcome unknown" if e.code == "outcome_unknown" else "write failed")
            raise
        if out is None:
            audit(ctx, who.user.id, "answer.review", res, "failure", "not found")
            raise ApiError(404, "not_found", "Nothing was found here.")
        audit(ctx, who.user.id, "answer.review", res, "success", "reviewed")
        return out

    return r
