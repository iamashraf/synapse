"""Content-addressed blobs plus a SQLite file of metadata and status. The stored bytes are the stripped text."""
import hashlib
import os
import re
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Literal

from pydantic import Field, field_validator

from synapse.knowledge.studiodocs.limits import DAILY_UPLOADS, MAX_DOCS, DocRefused, check_bytes
from synapse.studio.blocks.common import Strict

_TAG = r"[a-z][a-z_]{0,31}"
_SHA = re.compile(r"[0-9a-f]{64}")

# Status machine (plan "Status machine"). Anything not listed raises.
MOVES: dict[str, frozenset[str]] = {
    "uploaded": frozenset({"checking"}),
    "checking": frozenset({"check_failed", "checked"}),
    "check_failed": frozenset(),
    "checked": frozenset({"pending"}),
    "pending": frozenset({"scheduled", "in_force", "rejected", "withdrawn"}),
    "scheduled": frozenset({"in_force", "superseded", "withdrawn"}),
    "in_force": frozenset({"superseded", "withdrawn"}),
    "superseded": frozenset(),
    "rejected": frozenset(),
    "withdrawn": frozenset(),
}

# Append-only. Version = number of entries applied; a file newer than this list is refused.
MIGRATIONS = [
    """
    create table docs (
        seq integer primary key autoincrement, id text unique not null, sha256 text unique not null,
        status text not null, uploader text not null, meta text not null, created_at text not null);
    create table status_log (
        doc_id text not null, from_status text not null, to_status text not null,
        actor text not null, reason_code text, at text not null);
    """,
]


class Question(Strict):
    text: str = Field(max_length=200)
    expect_heading: str = Field(max_length=120)   # the heading path the right passage sits under


class UploadMeta(Strict):
    title: str = Field(max_length=120)
    audience: Literal["public", "verified"]
    tags: list[str] = Field(max_length=8)
    owner: str = Field(max_length=60)
    proposed_effective_date: date | None = None
    supersedes: str | None = None
    questions: list[Question] = Field(min_length=3, max_length=12)

    @field_validator("title")
    @classmethod
    def _one_line(cls, v: str) -> str:
        if not v or any(ord(c) < 32 or ord(c) == 127 for c in v):
            raise ValueError("title must be one non-empty line")
        return v

    @field_validator("tags")
    @classmethod
    def _tags(cls, v: list[str]) -> list[str]:
        if not all(re.fullmatch(_TAG, t) for t in v):
            raise ValueError("bad tag")
        return v


@dataclass(frozen=True)
class Doc:
    id: str
    sha256: str
    status: str
    uploader: str
    meta: UploadMeta
    created_at: str


@dataclass(frozen=True)
class Page:
    items: tuple[Doc, ...]
    next: str | None


class DocStore:
    def __init__(self, root: Path | None = None, *, today: Callable[[], date] | None = None):
        self._root = Path(root if root is not None else os.environ["KNOWLEDGE_STUDIO_DIR"])
        self._blobs = self._root / "blobs"
        self._blobs.mkdir(parents=True, exist_ok=True)
        self._today = today or (lambda: datetime.now(timezone.utc).date())
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self._root / "docs.sqlite3", check_same_thread=False)
        self._migrate()

    def _migrate(self) -> None:
        with self._lock, self._db:
            self._db.execute("create table if not exists meta (key text primary key, value text not null)")
            row = self._db.execute("select value from meta where key='schema_version'").fetchone()
            have = int(row[0]) if row else 0
            if have > len(MIGRATIONS):
                raise RuntimeError(f"document store schema {have} is newer than this code ({len(MIGRATIONS)})")
            for script in MIGRATIONS[have:]:
                self._db.executescript(script)
            self._db.execute("insert or replace into meta values ('schema_version', ?)", (str(len(MIGRATIONS)),))

    def upload(self, uploader: str, data: bytes, meta: UploadMeta) -> Doc:
        text = check_bytes(data)
        stored = text.encode("utf-8")
        sha = hashlib.sha256(stored).hexdigest()
        now = datetime.now(timezone.utc)
        day = self._today().isoformat()
        with self._lock, self._db:
            q = self._db.execute
            if q("select 1 from docs where sha256=?", (sha,)).fetchone():
                raise DocRefused("duplicate_upload")
            if q("select count(*) from docs where uploader=? and substr(created_at,1,10)=?", (uploader, day)).fetchone()[0] >= DAILY_UPLOADS:
                raise DocRefused("daily_limit")
            if q("select count(*) from docs").fetchone()[0] >= MAX_DOCS:
                raise DocRefused("total_limit")
            self._write_blob(sha, stored)
            doc_id = "doc_" + uuid.uuid4().hex[:12]
            created = day + now.isoformat()[10:]
            q("insert into docs (id, sha256, status, uploader, meta, created_at) values (?,?,?,?,?,?)",
              (doc_id, sha, "uploaded", uploader, meta.model_dump_json(), created))
        return Doc(doc_id, sha, "uploaded", uploader, meta, created)

    def _write_blob(self, sha: str, data: bytes) -> None:
        path = self._blobs / sha
        if path.exists():
            return
        tmp = self._blobs / f"{sha}.{uuid.uuid4().hex}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    def blob(self, sha256: str) -> bytes | None:
        if not _SHA.fullmatch(sha256):
            return None
        try:
            data = (self._blobs / sha256).read_bytes()
        except OSError:
            return None
        return data if hashlib.sha256(data).hexdigest() == sha256 else None

    @staticmethod
    def _doc(r) -> Doc:
        return Doc(r[0], r[1], r[2], r[3], UploadMeta.model_validate_json(r[4]), r[5])

    _COLS = "id, sha256, status, uploader, meta, created_at"

    def get(self, doc_id: str) -> Doc | None:
        with self._lock:
            r = self._db.execute(f"select {self._COLS} from docs where id=?", (doc_id,)).fetchone()
        return self._doc(r) if r else None

    def list(self, *, status: str | None = None, after: str | None = None, limit: int = 25) -> Page:
        sql, args = f"select {self._COLS} from docs where seq > coalesce((select seq from docs where id=?), 0)", [after]
        if status:
            sql, args = sql + " and status=?", args + [status]
        with self._lock:
            rows = self._db.execute(sql + " order by seq limit ?", args + [limit + 1]).fetchall()
        items = tuple(self._doc(r) for r in rows[:limit])
        return Page(items, items[-1].id if len(rows) > limit else None)

    def set_status(self, doc_id: str, status: str, *, actor: str, reason_code: str | None = None) -> Doc:
        with self._lock, self._db:
            r = self._db.execute("select status from docs where id=?", (doc_id,)).fetchone()
            if r is None:
                raise ValueError("unknown document")
            if status not in MOVES.get(r[0], ()):
                raise ValueError(f"illegal status move {r[0]} -> {status}")
            self._db.execute("update docs set status=? where id=?", (status, doc_id))
            self._db.execute("insert into status_log values (?,?,?,?,?,?)",
                             (doc_id, r[0], status, actor, reason_code, datetime.now(timezone.utc).isoformat()))
        return self.get(doc_id)
