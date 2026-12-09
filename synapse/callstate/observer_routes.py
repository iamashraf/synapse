"""What the observers report about a call, beside their signals: which turns each one judged (coverage) and the post-call
review. Both live in their own tables, not in call_events, which is trimmed: an old call must not read as "not observed".

  POST /calls/{id}/coverage           observer identity (P36): per (observer, transcript line) a closed status
  GET  /calls/{id}/review-input       observer identity (P36): an ended call's masked transcript and closed decision rows
  POST /calls/{id}/post-call-review   observer identity (P36): the reviewer's result for an ended call, once per call

A line with no coverage row was never reported: the console shows that observer as not running for it. Review text is
model-written from masked caller speech: it is masked again here, capped, and never holds a long digit run."""
import json
import logging
from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from synapse.guard import mask_display
from synapse.versioned import iso_z

from .ctx import Ctx
from .scores import Score
from .transcript import mask

log = logging.getLogger(__name__)

LINE_OBSERVERS = ("guard", "sentiment", "quality")  # the per-line observers; the reviewer reports through its own route
# ok: judged. error, timeout: the model call failed. dropped: the observer's queue was full. spend_cap, cap_unreadable: the
# day's cap stopped the model call. no_prompt: no active prompt. no_model: its model could not be set up (no login, no
# local model). off: not switched on. ok_stronger: judged by the stronger model after the first reply failed validation. A review is also "empty": the call had no line to review.
STATUSES = ("ok", "error", "timeout", "dropped", "spend_cap", "cap_unreadable", "no_prompt", "no_model", "off", "ok_stronger")
REVIEW_STATUSES = (*STATUSES[:3], *STATUSES[4:-1], "empty")
TEXT_MAX, SUMMARY_MAX, ITEMS_MAX = 160, 600, 5

COVERAGE = """CREATE TABLE IF NOT EXISTS observer_coverage(
    call_id TEXT NOT NULL, observer TEXT NOT NULL, turn INT NOT NULL, status TEXT NOT NULL, at REAL NOT NULL,
    PRIMARY KEY(call_id, observer, turn))"""
REVIEWS = """CREATE TABLE IF NOT EXISTS observer_reviews(call_id TEXT PRIMARY KEY, status TEXT NOT NULL, data TEXT NOT NULL,
    at REAL NOT NULL)"""


def init(conn) -> None:
    conn.execute(COVERAGE)
    conn.execute(REVIEWS)


def delete_call(conn, call_id: str) -> None:
    conn.execute("DELETE FROM observer_coverage WHERE call_id=?", (call_id,))
    conn.execute("DELETE FROM observer_reviews WHERE call_id=?", (call_id,))


def read(conn, call_id: str) -> dict:
    """What Explain shows: coverage, the stored review or None, the newest quality check per line, every signal and every
    intervention that landed."""
    cov = [{"observer": o, "turn": t, "status": s} for o, t, s in conn.execute(
        "SELECT observer, turn, status FROM observer_coverage WHERE call_id=? ORDER BY turn, observer", (call_id,)).fetchall()]
    row = conn.execute("SELECT status, data FROM observer_reviews WHERE call_id=?", (call_id,)).fetchone()
    from . import store  # store imports this module
    return {"coverage": cov, "review": None if row is None else {"status": row[0], **json.loads(row[1])},
            "quality": store.quality_checks(conn, call_id), "signals": store.signal_history(conn, call_id),
            "interventions": [{"kind": k, "code": c, "source": s, "turn": t, "at": iso_z(at)} for k, c, s, t, at in conn.execute(
                "SELECT kind, code, source, turn, at FROM hitl_interventions WHERE call_id=? ORDER BY id", (call_id,)).fetchall()]}


def review_row(conn, call_id: str) -> tuple | None:
    """(status, data json) of the call's post-call review, or None: the wall row's score and gist (overview.py)."""
    row = conn.execute("SELECT status, data FROM observer_reviews WHERE call_id=?", (call_id,)).fetchone()
    return None if row is None else tuple(row)


def observed(store, call_id: str) -> tuple[dict[int, str], int | None]:
    """For the measures: the quality verdict per judged line, and the post-call review's quality."""
    row = store.conn.execute("SELECT data FROM observer_reviews WHERE call_id=? AND status='ok'", (call_id,)).fetchone()
    return store.quality_of(call_id), None if row is None else json.loads(row[0]).get("quality")


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CoverageItem(_Closed):
    observer: Literal[LINE_OBSERVERS]  # type: ignore[valid-type]
    turn: int = Field(ge=0)
    status: Literal[STATUSES]  # type: ignore[valid-type]


class CoverageBody(_Closed):
    items: list[CoverageItem] = Field(min_length=1, max_length=32)


class Question(_Closed):
    turn: int | None = Field(None, ge=0)  # the transcript line the decision was on; None: the call as a whole
    about: str = Field(max_length=400)


class ReviewBody(_Closed):
    status: Literal[REVIEW_STATUSES]  # type: ignore[valid-type]
    summary: str = Field("", max_length=1200)
    quality: int | None = Field(None, ge=1, le=5)
    quality_by: str = Field("", max_length=32, pattern=r"^[a-z_]*$")  # the fact that set the score (control/observers.score_review)
    went_well: list[str] = Field(default_factory=list, max_length=ITEMS_MAX)
    went_badly: list[str] = Field(default_factory=list, max_length=ITEMS_MAX)
    questions: list[Question] = Field(default_factory=list, max_length=ITEMS_MAX)
    partial: bool = False  # the reviewer did not see every line (a line the transcript no longer holds)
    model: str = Field("", max_length=64, pattern=r"^[A-Za-z0-9._:/-]*$")
    input_tokens: int = Field(0, ge=0)
    output_tokens: int = Field(0, ge=0)
    cost_usd: float = Field(0.0, ge=0)

    @model_validator(mode="after")
    def _shape(self):
        if (self.status == "ok") != (self.quality is not None):
            raise ValueError("quality")
        if self.status != "ok" and (self.summary or self.went_well or self.went_badly or self.questions):
            raise ValueError("a review that did not run carries no text")
        if any(len(t) > 400 for t in self.went_well + self.went_badly):
            raise ValueError("text")
        return self


def router(ctx: Ctx) -> APIRouter:
    r = APIRouter()

    def clean(call: dict, text: str, cap: int = TEXT_MAX) -> str:
        """Masked as the stored call summary is (a PIN, a card number, any 4+ digit run; a turn number or opening hours stay), then capped."""
        for secret in (call.get("keypad_token", ""), call.get("worker_token", "")):
            if secret:
                text = text.replace(secret, "[removed]")
        return mask_display(text, durations=True)[:cap]  # durations: opening hours stay readable on a line with no secret cue

    @r.post("/calls/{call_id}/coverage", status_code=204)
    def coverage(call_id: str, body: CoverageBody):
        """Upsert per (observer, line): a later report for the same line replaces the earlier one. Ended calls are accepted:
        an observer can finish a line after the hang-up."""
        ctx.fresh(call_id)  # 404 for an unknown call
        now = ctx.wall()
        with ctx.lock, ctx.store.tx():  # every line's row, or none
            for i in body.items:
                ctx.store.conn.execute("INSERT INTO observer_coverage(call_id, observer, turn, status, at) VALUES(?,?,?,?,?) "
                                       "ON CONFLICT(call_id, observer, turn) DO UPDATE SET status=excluded.status, at=excluded.at",
                                       (call_id, i.observer, i.turn, i.status, now))
        return Response(status_code=204)

    @r.get("/calls/{call_id}/review-input")
    def review_input(call_id: str) -> dict:
        """An ended call's final lines (masked on write, masked again here) and call-state's closed decision rows."""
        call = ctx.fresh(call_id)
        if call["state"] != "ended":
            raise HTTPException(409, "call not ended")
        lines = [{"who": l["who"], "seq": l["seq"], "text": mask(l.get("text") or "", ())}
                 for l in call.get("transcript") or [] if l.get("final", True) and l.get("who") in ("caller", "agent")]
        try:
            found = ctx.call_explain(call_id) if ctx.call_explain is not None else None
        except Exception as e:  # the audit file is unreadable: the review runs on the transcript and says so
            log.warning("review input: decisions unreadable: %s", type(e).__name__)
            found = None
        keep = ("at", "action", "outcome", "reason", "rules", "step")
        decisions = [{k: d[k] for k in keep if k in d} for d in (found or {}).get("items", [])]
        return {"lines": lines, "decisions": decisions, "decisions_state": "unavailable" if found is None else "ok"}

    @r.post("/calls/{call_id}/post-call-review", status_code=204)
    def post_review(call_id: str, body: ReviewBody):
        call = ctx.fresh(call_id)
        if call["state"] != "ended":
            raise HTTPException(409, "call not ended")
        data = {"summary": clean(call, body.summary, SUMMARY_MAX) if body.summary else "", "quality": body.quality, "quality_by": body.quality_by,
                "went_well": [clean(call, t) for t in body.went_well], "went_badly": [clean(call, t) for t in body.went_badly],
                "questions": [{"turn": q.turn, "about": clean(call, q.about)} for q in body.questions], "partial": body.partial,
                "model": body.model, "input_tokens": body.input_tokens, "output_tokens": body.output_tokens,
                "cost_usd": round(body.cost_usd, 6)}
        with ctx.lock, ctx.store.tx():  # the "one review per call" check and the write in one transaction
            if ctx.store.conn.execute("SELECT 1 FROM observer_reviews WHERE call_id=? AND status='ok'", (call_id,)).fetchone():
                return Response(status_code=204)  # one review per call: a done review is never replaced
            ctx.store.conn.execute("INSERT INTO observer_reviews(call_id, status, data, at) VALUES(?,?,?,?) "
                                   "ON CONFLICT(call_id) DO UPDATE SET status=excluded.status, data=excluded.data, at=excluded.at",
                                   (call_id, body.status, json.dumps(data), ctx.wall()))
        if body.status == "ok":
            ctx.scores.put(Score(call_id, 0, "review", str(body.quality), call.get("trace_id"), f"{body.quality_by}: {data['summary']}" if body.quality_by else data["summary"]))
        return Response(status_code=204)

    return r
