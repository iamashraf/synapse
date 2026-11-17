"""Knowledge answers for supervisors and admins: GET /api/answers, GET /api/answers/{answer_id} (action answer.read).

Read-only. The rows come from the knowledge service's answer log over mutual TLS as the console identity (the service allows
only that identity). Every string leaves through the models below, masked again, and a key the models do not name is dropped.
The detail read writes one audit row (answer:<id>, no body); the list writes none. Any upstream failure is one fixed 503.
"""
import json
import logging
import re
from dataclasses import dataclass
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field, ValidationError

from synapse.tracing import inject_headers
from . import masking
from .auth import Subject, audit, require
from .calls_api import Id, Name, Stamp, _trace
from .errors import ApiError
from .masking import Masked, safe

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


@dataclass(frozen=True)
class AnswersConfig:
    client: httpx.AsyncClient | None = None   # to the knowledge service (base URL set); None: not configured, the routes answer 503


class Review(BaseModel):
    verdict: Literal["correct", "incorrect"]
    reviewed_at: Stamp = None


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
    trace_id: Id = None   # an id only: no link, no token
    spoken: Masked
    failures: list[Masked] = Field(max_length=10)
    checks: dict[Literal["citation", "figures", "advice", "currency"], Check]
    passages: list[Passage] = Field(max_length=6)


class ItemList(BaseModel):
    answers: list[Item] = Field(max_length=LIST_CAP)


masking.check_models([ItemList, Detail])


def build_router(cfg: AnswersConfig) -> APIRouter:
    r = APIRouter(prefix="/api")

    async def fetch(request: Request, path: str, params: dict | None = None) -> httpx.Response:
        """The upstream answer, or one fixed 503 for anything that is not a plain 200 or 404 (no upstream text travels on)."""
        if cfg.client is None:
            raise ApiError(503, "not_configured", "Answers are not configured on this server.")
        try:
            with _trace(request):
                resp = await cfg.client.get(path, params=params, headers=inject_headers({}))
        except httpx.HTTPError as e:
            log.warning(json.dumps({"event": "answers_upstream_failed", "error_type": type(e).__name__}))
            raise ApiError(503, *DOWN) from None
        if resp.status_code not in (200, 404) or len(resp.content) > MAX_BODY:
            log.warning(json.dumps({"event": "answers_upstream_failed", "status": resp.status_code}))
            raise ApiError(503, *DOWN)
        return resp

    def parse(model, resp: httpx.Response):
        try:
            return model.model_validate(resp.json()).model_dump()
        except (ValueError, ValidationError):
            log.warning(json.dumps({"event": "answers_upstream_failed", "error_type": "shape"}))
            raise ApiError(503, *DOWN) from None

    @r.get("/answers")
    async def list_answers(request: Request, call_id: Annotated[str | None, Query(pattern=CALL_ID)] = None, unreviewed: bool = False,
                           limit: Annotated[int, Query(ge=1, le=LIST_CAP)] = 50, _: Subject = Depends(require("answer.read"))):
        params = {"limit": limit, "unreviewed": str(unreviewed).lower(), **({"call_id": call_id} if call_id else {})}
        resp = await fetch(request, "/answers", params)
        if resp.status_code != 200:
            raise ApiError(503, *DOWN)
        return parse(ItemList, resp)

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

    return r
