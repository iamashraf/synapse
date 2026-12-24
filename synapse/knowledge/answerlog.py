"""The answer log: one row per spoken knowledge answer, kept 90 days, with human review verdicts.

SQLite in WAL mode, parameterised SQL, one short connection per call (the service's routes run in threads).
The question and the spoken text are masked again on store. Logs carry ids and counts only."""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from collections.abc import Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from synapse.guard import mask_display
from synapse.knowledge.passages import DOMAIN_TAGS

log = logging.getLogger("synapse.knowledge")
Check = Literal["pass", "fail", "not_run"]
REVIEWER = re.compile(r"^[a-z][a-z0-9_.-]{1,40}$")
SERVED_LABEL = re.compile(r"[A-Za-z0-9_:.-]{1,60}")   # a provider, a route name or why a route was taken (tags, scope, default, fallback:<code>)
RUN = 6   # words: a reviewed question that shares a run this long with a held-out question is not exported
SCHEMA = """
CREATE TABLE IF NOT EXISTS answers (answer_id TEXT PRIMARY KEY, call_id TEXT NOT NULL, created_at TEXT NOT NULL, body TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS answers_call ON answers (call_id);
CREATE INDEX IF NOT EXISTS answers_created ON answers (created_at);
CREATE TABLE IF NOT EXISTS reviews (id INTEGER PRIMARY KEY AUTOINCREMENT, answer_id TEXT NOT NULL, verdict TEXT NOT NULL,
                                    reviewer TEXT NOT NULL, note TEXT NOT NULL, reviewed_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS reviews_answer ON reviews (answer_id);
"""


def _z(t: datetime) -> str:
    """RFC 3339 UTC with a Z, the form the console's Stamp accepts."""
    return t.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _zs(v: str) -> str:
    """A stored time in the Z form."""
    return v[:-6] + "Z" if v.endswith("+00:00") else v


def truncate_wal(db: sqlite3.Connection) -> None:
    """Fold the WAL into the file and cut it, so no old page image stays. A reader still open leaves it undone: raise, so the caller tries again."""
    busy, in_log, folded = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    if busy or in_log != folded:
        raise sqlite3.OperationalError("wal checkpoint incomplete")


class AnswerRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answer_id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
    call_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
    trace_id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")] | None = None
    agent: Annotated[str, StringConstraints(max_length=40)]
    question: Annotated[str, StringConstraints(max_length=300)]
    passages: Annotated[list[dict], Field(max_length=6)]
    cited: Annotated[list[str], Field(max_length=6)]
    spoken: Annotated[str, StringConstraints(max_length=2000)]
    status: Annotated[str, StringConstraints(max_length=20)]
    failures: Annotated[list[str], Field(max_length=10)]
    checks: dict[Literal["citation", "figures", "advice", "currency"], Check]
    model_calls: int = Field(ge=0)
    tokens: dict[Literal["input", "cache_read", "cache_creation", "output"], int]
    first_text_ms: int | None = None
    dropped: int = Field(0, ge=0)   # unmarked sentences the check dropped, and how many of them carried a figure: counts only
    dropped_figure: int = Field(0, ge=0)
    total_ms: int = Field(ge=0)
    stage_search_sent_ms: int | None = None   # ms from the turn's start (never negative: a search begun on the transcript reads 0), None when not reached; counts only
    stage_ground_returned_ms: int | None = None
    stage_model_request_ms: int | None = None
    stage_first_token_ms: int | None = None
    stage_first_release_ms: int | None = None
    stage_end_ms: int | None = None
    end_of_turn_wait_ms: int | None = Field(None, ge=0)   # the caller's last speech to the final transcript, the library's end_of_turn_delay
    ack_at_ms: int | None = Field(None, ge=0)   # the neutral line's release from the first search's start; None when none played
    searches: int = Field(0, ge=0)   # /search requests of the reply, the early ones included
    early_kept: bool = False   # the search begun before the turn hook was the one used
    escalation_eid: str | None = None
    gate_score: float | None = Field(None, ge=0, le=1)   # the reply's highest search gate score
    tags: Annotated[list[Literal[tuple(sorted(DOMAIN_TAGS))]], Field(max_length=10)] = []   # domain tags of the passages shown
    low_confidence: bool = False   # a search was thin (the service's flag, whose threshold is configurable): stored at write time
    searched_tags: Annotated[list[Literal[tuple(sorted(DOMAIN_TAGS))]], Field(max_length=10)] = []   # the agent's search tags: a refusal shows no passages, so `tags` is empty
    provider: Annotated[str, StringConstraints(pattern=rf"^({SERVED_LABEL.pattern})?$")] = ""   # who served the evidence, and by which route and why: empty on a record from before they were kept
    route: Annotated[str, StringConstraints(pattern=rf"^({SERVED_LABEL.pattern})?$")] = ""
    route_why: Annotated[str, StringConstraints(pattern=rf"^({SERVED_LABEL.pattern})?$")] = ""
    created_at: str

    @field_validator("created_at")
    @classmethod
    def _utc(cls, v: str) -> str:   # one format, so a string comparison orders rows by time
        t = datetime.fromisoformat(v)
        return _z(t if t.tzinfo else t.replace(tzinfo=UTC))

    @field_validator("passages")
    @classmethod
    def _keys(cls, v: list[dict]) -> list[dict]:
        keys = {"passage_id", "n", "document", "doc_id", "effective_date", "superseded_by", "tags"}
        if any(set(p) - keys for p in v):
            raise ValueError("unknown passage key")
        return v


MISS_DAYS = 14
MISS_ROWS = 5000   # most rows one read scans
MISS_REASONS = ("not_in_corpus", "failed_check", "partial", "low_grounding", "reviewed_incorrect")


def miss_reason(a: dict) -> tuple[str, str | None] | None:
    """(reason, sub-code) for an answer that missed, else None. Derived on read, first match wins. `unavailable`, `ack` and `unclear`
    (code asked the caller to say it again) never miss."""
    status = a["status"]
    if status in ("unavailable", "ack", "unclear"):
        return None
    if status == "refused_in_code":
        return "not_in_corpus", None
    if status == "model_error":
        return "failed_check", "model_error"
    if status == "replaced":
        f = a.get("failures") or []
        if f == ["declined"]:
            return "not_in_corpus", None   # the model said it has no information: the documents had no answer
        sub = "uncited" if "uncited" in f or "source" in f else next((c for c in ("figures", "advice") if c in f), None)
        return "failed_check", sub or ("currency" if (a.get("checks") or {}).get("currency") == "fail" else "other")
    if status == "partial":
        return "partial", None
    if a.get("low_confidence"):
        return "low_grounding", None
    if (a.get("review") or {}).get("verdict") == "incorrect":
        return "reviewed_incorrect", None
    return None


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def db_path() -> Path:
    """The answer log file: KNOWLEDGE_DB, else results/knowledge/answers.db. The data volume's other files sit beside it."""
    return Path(os.environ.get("KNOWLEDGE_DB", "results/knowledge/answers.db"))


class AnswerLog:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.execute("PRAGMA secure_delete=ON")  # per connection: a purge zeroes the freed pages, so the text leaves the file
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def add(self, r: AnswerRecord) -> bool:
        r = r.model_copy(update={"question": mask_display(r.question)[:300], "spoken": mask_display(r.spoken)[:2000]})
        with self._db() as db:
            cur = db.execute("INSERT OR IGNORE INTO answers (answer_id, call_id, created_at, body) VALUES (?, ?, ?, ?)",
                             (r.answer_id, r.call_id, r.created_at, r.model_dump_json()))
            stored = cur.rowcount == 1
        log.info("answer_log add call_id=%s answer_id=%s stored=%s", r.call_id, r.answer_id, stored)
        return stored

    @staticmethod
    def _row(row: sqlite3.Row, review: sqlite3.Row | None) -> dict:
        out = json.loads(row["body"])
        out["created_at"] = _zs(out["created_at"])
        out["review"] = None if review is None else {k: review[k] for k in ("verdict", "reviewer", "note", "reviewed_at")}
        if out["review"]:
            out["review"]["reviewed_at"] = _zs(out["review"]["reviewed_at"])
        return out

    _LATEST = ("SELECT * FROM reviews WHERE answer_id = ? ORDER BY id DESC LIMIT 1")

    def get(self, answer_id: str) -> dict | None:
        with self._db() as db:
            row = db.execute("SELECT body FROM answers WHERE answer_id = ?", (answer_id,)).fetchone()
            return None if row is None else self._row(row, db.execute(self._LATEST, (answer_id,)).fetchone())

    def list(self, *, call_id: str | None = None, unreviewed: bool = False, reviewed: bool = False, limit: int = 50, newest_first: bool = False) -> list[dict]:
        sql, args = "SELECT answer_id, body FROM answers WHERE 1=1", []
        if call_id is not None:
            sql, args = sql + " AND call_id = ?", args + [call_id]
        if unreviewed:
            sql += " AND answer_id NOT IN (SELECT answer_id FROM reviews)"
        if reviewed:
            sql += " AND answer_id IN (SELECT answer_id FROM reviews)"
        with self._db() as db:
            order = "created_at DESC, answer_id DESC" if newest_first else "created_at, answer_id"
            rows = db.execute(f"{sql} ORDER BY {order} LIMIT ?", (*args, max(1, min(int(limit), 1000)))).fetchall()
            return [self._row(r, db.execute(self._LATEST, (r["answer_id"],)).fetchone()) for r in rows]

    def misses(self, days: int = MISS_DAYS, *, agent: str | None = None, reason: str | None = None, limit: int = 50) -> dict:
        """Counts by reason and tag over the window, and the newest rows. `by_reason` ignores the reason filter (it is the breakdown);
        the tag counts, total and rows follow it. `repeats` counts rows with the same lowercased masked question in the window."""
        cutoff = _z(datetime.now(UTC) - timedelta(days=days))
        with self._db() as db:
            rows = db.execute("SELECT answer_id, body FROM answers WHERE created_at >= ? ORDER BY created_at DESC, answer_id DESC LIMIT ?",
                              (cutoff, MISS_ROWS)).fetchall()
            latest = {r[0]: r[1] for r in db.execute("SELECT answer_id, verdict FROM reviews WHERE id IN (SELECT MAX(id) FROM reviews GROUP BY answer_id)")}
        found = []
        for r in rows:
            a = json.loads(r["body"])
            if agent is not None and a["agent"] != agent:
                continue
            a["review"] = {"verdict": latest[r["answer_id"]]} if r["answer_id"] in latest else None
            if hit := miss_reason(a):
                found.append((a, *hit))
        asked: dict[str, int] = {}
        for a, *_ in found:
            asked[a["question"].lower()] = asked.get(a["question"].lower(), 0) + 1
        by_reason = {k: n for k in MISS_REASONS if (n := sum(1 for _, why, _s in found if why == k))}
        shown = [x for x in found if reason in (None, x[1])]
        by_tag: dict[str, int] = {}
        for a, *_ in shown:
            for t in a.get("searched_tags") or a.get("tags") or []:
                by_tag[t] = by_tag.get(t, 0) + 1
        return {"days": days, "total": len(shown), "by_reason": by_reason, "by_tag": dict(sorted(by_tag.items(), key=lambda kv: (-kv[1], kv[0]))),
                "rows": [{"answer_id": a["answer_id"], "agent": a["agent"], "reason": why, "sub": sub, "tags": a.get("searched_tags") or a.get("tags") or [],
                          "gate_score": a.get("gate_score"), "created_at": _zs(a["created_at"]), "question": a["question"],
                          "repeats": asked[a["question"].lower()]} for a, why, sub in shown[:max(1, min(int(limit), 100))]]}

    def review(self, answer_id: str, verdict: Literal["correct", "incorrect"], reviewer: str, note: str = "") -> str:
        """Append a review (the latest wins); returns its reviewed_at."""
        if verdict not in ("correct", "incorrect") or not REVIEWER.fullmatch(reviewer) or len(note) > 500:
            raise ValueError("invalid review")
        with self._db() as db:
            if db.execute("SELECT 1 FROM answers WHERE answer_id = ?", (answer_id,)).fetchone() is None:
                raise KeyError(answer_id)
            at = _z(datetime.now(UTC))
            db.execute("INSERT INTO reviews (answer_id, verdict, reviewer, note, reviewed_at) VALUES (?, ?, ?, ?, ?)",
                       (answer_id, verdict, reviewer, mask_display(note), at))
        return at

    @staticmethod
    def _is(p: dict, doc_id: str, title: str | None) -> bool:
        """Whether a passage is of the document. A record from before doc_id was kept has no doc_id: it names the document by its title."""
        return p.get("doc_id") == doc_id or ("doc_id" not in p and p.get("document") in tuple(n for n in (doc_id, title) if n))

    @classmethod
    def _shows(cls, body: dict, doc_id: str, title: str | None = None) -> bool:
        """Whether a record shows a passage of the document, cited or not."""
        return any(cls._is(p, doc_id, title) for p in body.get("passages", []))

    @staticmethod
    def _candidates(db: sqlite3.Connection, doc_id: str, title: str | None) -> list[sqlite3.Row]:
        """The rows whose body holds the id, or the title in either JSON spelling (a record is stored with its characters raw, and rewritten with them escaped)."""
        needles = [doc_id] * 3 if title is None else [doc_id, json.dumps(title)[1:-1], json.dumps(title, ensure_ascii=False)[1:-1]]
        return db.execute("SELECT answer_id, body FROM answers WHERE instr(body, ?) > 0 OR instr(body, ?) > 0 OR instr(body, ?) > 0", needles).fetchall()

    def citing(self, doc_id: str, title: str | None = None) -> list[str]:
        """The ids of the answers that showed a passage of the document."""
        with self._db() as db:
            rows = self._candidates(db, doc_id, title)
        return [r["answer_id"] for r in rows if self._shows(json.loads(r["body"]), doc_id, title)]

    def scrub_spoken(self, doc_id: str, removed: str, title: str | None = None) -> int:
        """For an erasure: the spoken text of every answer that showed the document becomes `removed`, its stored title becomes the id, and its review notes
        become `removed`. The citation (id, edition, dates) stays. Then the WAL is truncated, so no old copy stays in it: a reader still open raises, and the caller
        repeats the scrub. `title` is the document's own, for a record from before doc_id was kept. Returns how many answers changed."""
        changed = 0
        with self._db() as db:
            for row in self._candidates(db, doc_id, title):
                body = json.loads(row["body"])
                if not self._shows(body, doc_id, title):
                    continue
                old = json.dumps(body)
                body["spoken"] = removed
                body["passages"] = [p | {"document": doc_id} if self._is(p, doc_id, title) else p for p in body["passages"]]
                db.execute("UPDATE reviews SET note=? WHERE answer_id=?", (removed, row["answer_id"]))
                if json.dumps(body) != old:
                    db.execute("UPDATE answers SET body=? WHERE answer_id=?", (json.dumps(body), row["answer_id"]))
                    changed += 1
        with self._db() as db:
            truncate_wal(db)
        return changed

    def purge(self, days: int = 90) -> int:
        cutoff = _z(datetime.now(UTC) - timedelta(days=days))
        with self._db() as db:
            db.execute("DELETE FROM reviews WHERE answer_id IN (SELECT answer_id FROM answers WHERE created_at < ?)", (cutoff,))
            n = db.execute("DELETE FROM answers WHERE created_at < ?", (cutoff,)).rowcount
        log.info("answer_log purge removed=%d", n)
        return n

    def export_reviewed(self, out: Path, heldout: Sequence[str]) -> int:
        """Reviewed questions for the tuning set. One that shares a 6-word run with any held-out question is left out
        (a question shorter than 6 words is left out when the whole of it is a run of a held-out question)."""
        held = [_words(q) for q in heldout]
        rows = []
        for a in self.list(reviewed=True, limit=1000, newest_first=True):   # the newest reviewed rows, not the oldest of any status
            w = _words(a["question"])
            k = min(RUN, len(w))
            grams = {tuple(w[i:i + k]) for i in range(len(w) - k + 1)}
            if k and any(tuple(h[i:i + k]) in grams for h in held for i in range(len(h) - k + 1)):
                continue
            rows.append({"question": mask_display(a["question"]),   # masked again on the way out
                         "verdict": a["review"]["verdict"], "answer_id": a["answer_id"],
                         "cited_docs": list(dict.fromkeys(p["document"] for p in a["passages"] if p["passage_id"] in a["cited"]))})
        Path(out).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return len(rows)

