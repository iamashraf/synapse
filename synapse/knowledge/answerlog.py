"""The answer log: one row per spoken knowledge answer, kept 90 days, with human review verdicts.

SQLite in WAL mode, parameterised SQL, one short connection per call (the service's routes run in threads).
The question and the spoken text are masked again on store. Logs carry ids and counts only."""
from __future__ import annotations

import json
import logging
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
    """A stored time in the Z form: rows an older release wrote carry +00:00."""
    return v[:-6] + "Z" if v.endswith("+00:00") else v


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
    total_ms: int = Field(ge=0)
    escalation_eid: str | None = None
    gate_score: float | None = Field(None, ge=0, le=1)   # the reply's highest search gate score
    tags: Annotated[list[Literal[tuple(sorted(DOMAIN_TAGS))]], Field(max_length=10)] = []   # domain tags of the passages shown
    created_at: str

    @field_validator("created_at")
    @classmethod
    def _utc(cls, v: str) -> str:   # one format, so a string comparison orders rows by time
        t = datetime.fromisoformat(v)
        return _z(t if t.tzinfo else t.replace(tzinfo=UTC))

    @field_validator("passages")
    @classmethod
    def _keys(cls, v: list[dict]) -> list[dict]:
        keys = {"passage_id", "n", "document", "effective_date", "superseded_by", "tags"}
        if any(set(p) - keys for p in v):
            raise ValueError("unknown passage key")
        return v


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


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
            with db:   # commits on a clean exit, rolls back on an error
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

    def list(self, *, call_id: str | None = None, unreviewed: bool = False, limit: int = 50, newest_first: bool = False) -> list[dict]:
        sql, args = "SELECT answer_id, body FROM answers WHERE 1=1", []
        if call_id is not None:
            sql, args = sql + " AND call_id = ?", args + [call_id]
        if unreviewed:
            sql += " AND answer_id NOT IN (SELECT answer_id FROM reviews)"
        with self._db() as db:
            order = "created_at DESC, answer_id DESC" if newest_first else "created_at, answer_id"
            rows = db.execute(f"{sql} ORDER BY {order} LIMIT ?", (*args, max(1, min(int(limit), 1000)))).fetchall()
            return [self._row(r, db.execute(self._LATEST, (r["answer_id"],)).fetchone()) for r in rows]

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
        for a in self.list(limit=1000):
            if a["review"] is None:
                continue
            w = _words(a["question"])
            k = min(RUN, len(w))
            grams = {tuple(w[i:i + k]) for i in range(len(w) - k + 1)}
            if k and any(tuple(h[i:i + k]) in grams for h in held for i in range(len(h) - k + 1)):
                continue
            rows.append({"question": mask_display(a["question"]),   # rows stored before a masker was added are masked again on the way out
                         "verdict": a["review"]["verdict"], "answer_id": a["answer_id"],
                         "cited_docs": list(dict.fromkeys(p["document"] for p in a["passages"] if p["passage_id"] in a["cited"]))})
        Path(out).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return len(rows)

