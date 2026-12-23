"""The answer log routes: POST /answers (a worker's record, checked against call state), the console's reads and the review."""
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import FastAPI, Header, Query, Request
from fastapi.responses import JSONResponse
from opentelemetry import trace
from opentelemetry.propagate import extract
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from synapse.guard import mask_display
from synapse.ids import HEX32 as ANSWER_ID
from synapse.knowledge.answerlog import MISS_REASONS, AnswerLog, AnswerRecord
from synapse.knowledge.callstate_client import CallStateClient
from synapse.knowledge.gates import MAX_TOKEN

log = logging.getLogger("synapse.knowledge")
PURGE_EVERY = 24 * 3600.0   # seconds between purges of answer records older than 90 days
LIST_CAP = 100   # the most rows one GET /answers returns
CALL_ID = r"^[A-Za-z0-9_-]{1,64}$"


class ReviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    verdict: Literal["correct", "incorrect"]
    reviewer: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{1,40}$")]
    note: str = Field("", max_length=500)   # stored masked for the tuning export; never returned


def answer_view(a: dict, full: bool) -> dict:
    """What the console may read of an answer record: masked again on the way out, no token counts, no reviewer name or note."""
    out = {"answer_id": a["answer_id"], "call_id": a["call_id"], "created_at": a["created_at"], "agent": a["agent"],
           "question": mask_display(a["question"]), "status": a["status"], "gate_score": a.get("gate_score"), "cited": a["cited"],
           "tags": a.get("tags", []), "review": None if a["review"] is None else {k: a["review"][k] for k in ("verdict", "reviewed_at")}}
    if full:
        out |= {"trace_id": a.get("trace_id"), "spoken": mask_display(a["spoken"]), "failures": [mask_display(f) for f in a["failures"]],
                "checks": a["checks"], "passages": [{k: p.get(k) for k in ("passage_id", "n", "document", "tags")} for p in a["passages"]]} | {
            k: a.get(k) or None for k in ("provider", "route", "route_why")}   # a record from before they were kept has none
    return out


def add_answer_routes(app: FastAPI, answer_log: AnswerLog, callstate: CallStateClient, purged_at: Callable[[], dict[str, str]] | None = None) -> None:
    """Purges records past retention now and then at most once every PURGE_EVERY seconds, on a write. `purged_at`: doc id -> when it was purged; a citation of one carries it."""
    answer_log.purge()
    last_purge = time.monotonic()

    @app.post("/answers")
    def store_answer(body: AnswerRecord, request: Request, authorization: str = Header(""), x_caller_sid: str = Header("")):
        nonlocal last_purge
        token = authorization.removeprefix("Bearer ")
        try:
            if not token or len(token) > MAX_TOKEN:
                raise PermissionError
            callstate.get_state(body.call_id, token, x_caller_sid)
        except PermissionError:
            return JSONResponse({"detail": "forbidden"}, status_code=403)
        except Exception as e:
            log.warning("call_id=%s answer: call-state check failed: %s", body.call_id, type(e).__name__)
            return JSONResponse({"detail": "call state unavailable"}, status_code=503)
        body = body.model_copy(update={"created_at": datetime.now(UTC).isoformat(timespec="seconds")})   # retention and order follow this service's clock, never the worker's
        if body.trace_id is None:   # the worker sends traceparent: its trace is the record's
            ctx = trace.get_current_span(extract(request.headers)).get_span_context()
            if ctx.is_valid:
                body = body.model_copy(update={"trace_id": f"{ctx.trace_id:032x}"})
        try:
            stored = answer_log.add(body)
            if time.monotonic() - last_purge >= PURGE_EVERY:
                last_purge = time.monotonic()
                answer_log.purge()
        except Exception:
            log.warning("call_id=%s answer record not stored", body.call_id)
            return JSONResponse({"detail": "answer log unavailable"}, status_code=503)
        return {"stored": stored}

    @app.get("/answers")
    def list_answers(call_id: Annotated[str | None, Query(pattern=CALL_ID)] = None, unreviewed: bool = False,
                     limit: Annotated[int, Query(ge=1, le=LIST_CAP)] = 50):
        """Newest first, at most `limit` (never above LIST_CAP). Read-only; the console identity only (the policy table)."""
        try:
            rows = answer_log.list(call_id=call_id, unreviewed=unreviewed, limit=limit, newest_first=True)
        except Exception as e:
            log.warning("answer log list failed: %s", type(e).__name__)
            return JSONResponse({"detail": "answer log unavailable"}, status_code=503)
        return {"answers": [answer_view(a, False) for a in rows]}

    @app.get("/answers/misses")
    def answer_misses(agent: Annotated[str | None, Query(pattern=r"^[a-z][a-z0-9_]{0,39}$")] = None,
                      reason: Literal[MISS_REASONS] | None = None):  # type: ignore[valid-type]
        """Counts by reason and tag over the last MISS_DAYS days and the newest rows, questions masked. Read-only; the console identity only."""
        try:
            out = answer_log.misses(agent=agent, reason=reason)
        except Exception as e:
            log.warning("answer log misses failed: %s", type(e).__name__)
            return JSONResponse({"detail": "answer log unavailable"}, status_code=503)
        return out | {"rows": [r | {"question": mask_display(r["question"])} for r in out["rows"]]}

    @app.get("/answers/{answer_id}")
    def get_answer(answer_id: str):
        try:
            row = answer_log.get(answer_id) if ANSWER_ID.fullmatch(answer_id) else None
        except Exception as e:
            log.warning("answer log read failed: %s", type(e).__name__)
            return JSONResponse({"detail": "answer log unavailable"}, status_code=503)
        if row is None:   # a malformed id and a missing one look the same
            return JSONResponse({"detail": "not found"}, status_code=404)
        view = answer_view(row, True)
        gone = purged_at() if purged_at else {}
        keyed = [(p, gone.get(r.get("doc_id", r.get("document")))) for p, r in zip(view["passages"], row["passages"], strict=True)]   # by id: the title is not one
        return view | {"passages": [p | {"purged_at": at} if at else p for p, at in keyed]}

    @app.post("/answers/{answer_id}/review")
    def review_answer(answer_id: str, body: ReviewBody):
        """Latest wins. The write bearer only (WriteGate); the answer carries no reviewer and no note."""
        try:
            if not ANSWER_ID.fullmatch(answer_id):
                raise KeyError(answer_id)
            reviewed_at = answer_log.review(answer_id, body.verdict, body.reviewer, body.note)
        except KeyError:   # a malformed id and a missing one look the same
            return JSONResponse({"detail": "not found"}, status_code=404)
        except ValueError:
            return JSONResponse({"detail": "invalid request"}, status_code=422)
        except Exception as e:
            log.warning("answer review failed: %s", type(e).__name__)
            return JSONResponse({"detail": "answer log unavailable"}, status_code=503)
        log.info("answer review answer_id=%s verdict=%s", answer_id, body.verdict)
        return {"answer_id": answer_id, "review": {"verdict": body.verdict, "reviewed_at": reviewed_at}}
