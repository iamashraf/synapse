"""The purge ledger: one row per (purge request, provider) in its own SQLite file beside the outbox, and an append-only event table.

It is kept apart from the outbox on purpose. The outbox has one row per (document, provider) that the reconciler re-notes on every pass, and its events are
pruned after 30 days. A purge row must survive both. Nothing here is ever deleted: the rows and the events are the audit trail of a destruction, and the
only way to answer "was this purged, by whom, and did every store confirm". Ids, hashes, fixed codes and index versions only: no document text."""
import json
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

PENDING, VERIFIED, COMPLETE, NOT_HELD, FAILED = "pending", "verified", "complete", "not_held", "failed"
HOST = "(host)"   # the row of the host's own copies (the file and the answers): it also says that the document is purged when no provider can be sent a purge
SCHEMA = """CREATE TABLE IF NOT EXISTS purges (purge_request_id TEXT NOT NULL, provider TEXT NOT NULL, doc_id TEXT NOT NULL, reason TEXT NOT NULL,
  approved_by TEXT NOT NULL, audit_id TEXT NOT NULL, expected_sha TEXT NOT NULL, requested_at REAL NOT NULL, state TEXT NOT NULL, code TEXT NOT NULL DEFAULT '',
  attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0, checked_at REAL NOT NULL DEFAULT 0, purge_id TEXT NOT NULL DEFAULT '',
  purged_at TEXT NOT NULL DEFAULT '', index_version TEXT NOT NULL DEFAULT '', stores TEXT NOT NULL DEFAULT '{}', backups_expire_on TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (purge_request_id, provider));
CREATE INDEX IF NOT EXISTS purges_doc ON purges (doc_id);
CREATE TABLE IF NOT EXISTS purge_events (seq INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, doc_id TEXT NOT NULL, provider TEXT NOT NULL,
  purge_request_id TEXT NOT NULL, result TEXT NOT NULL, code TEXT NOT NULL);"""
FIELDS = ("purge_request_id", "provider", "doc_id", "reason", "approved_by", "audit_id", "expected_sha", "requested_at", "state", "code", "attempts", "next_at",
          "checked_at", "purge_id", "purged_at", "index_version", "stores", "backups_expire_on")


@dataclass(frozen=True)
class Row:
    purge_request_id: str
    provider: str
    doc_id: str
    reason: str
    approved_by: str
    audit_id: str
    expected_sha: str
    requested_at: float
    state: str
    code: str = ""
    attempts: int = 0
    next_at: float = 0.0
    checked_at: float = 0.0
    purge_id: str = ""
    purged_at: str = ""
    index_version: str = ""
    stores: dict = field(default_factory=dict)
    backups_expire_on: str = ""


class PurgeLedger:
    def __init__(self, path: Path, clock=time.time):
        self.clock, self._lock = clock, threading.Lock()
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)

    def _txn(self, work):
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                out = work(self._db)
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
            return out

    def _event(self, db, row_key: tuple[str, str, str], result: str, code: str = "") -> None:
        ts = datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        db.execute("INSERT INTO purge_events (ts, doc_id, provider, purge_request_id, result, code) VALUES (?,?,?,?,?,?)", (ts, *row_key, result, code))

    def add(self, doc_id: str, request_id: str, reason: str, approved_by: str, audit_id: str, targets: dict[str, tuple[str, str]]) -> bool:
        """The request, one row per provider: targets maps a provider to (the record hash it was read with, its first state). False when the request id is already there."""
        def work(db) -> bool:
            if db.execute("SELECT 1 FROM purges WHERE purge_request_id=?", (request_id,)).fetchone():
                return False
            for name, (sha, state) in {**targets, HOST: ("", COMPLETE)}.items():
                db.execute("INSERT INTO purges (purge_request_id, provider, doc_id, reason, approved_by, audit_id, expected_sha, requested_at, state) VALUES (?,?,?,?,?,?,?,?,?)",
                           (request_id, name, doc_id, reason, approved_by, audit_id, sha, self.clock(), state))
                self._event(db, (doc_id, name, request_id), "requested" if state == PENDING else state)
            return True
        return self._txn(work)

    def rows(self, *, doc_id: str | None = None, provider: str | None = None, request_id: str | None = None) -> list[Row]:
        where = [(c, v) for c, v in (("doc_id", doc_id), ("provider", provider), ("purge_request_id", request_id)) if v is not None]
        sql = f"SELECT {', '.join(FIELDS)} FROM purges" + (" WHERE " + " AND ".join(f"{c}=?" for c, _ in where) if where else "") + " ORDER BY requested_at, provider"
        with self._lock:
            found = self._db.execute(sql, tuple(v for _, v in where)).fetchall()
        return [Row(*r[:16], json.loads(r[16]), r[17]) for r in found]

    def purged(self, doc_id: str) -> bool:
        with self._lock:
            return self._db.execute("SELECT 1 FROM purges WHERE doc_id=? LIMIT 1", (doc_id,)).fetchone() is not None

    def purged_at(self) -> dict[str, str]:
        """doc id -> when the host purged it, as an RFC 3339 UTC stamp."""
        with self._lock:
            found = self._db.execute("SELECT doc_id, requested_at FROM purges WHERE provider=?", (HOST,)).fetchall()
        return {d: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") for d, t in found}

    def purged_ids(self) -> set[str]:
        with self._lock:
            return {r[0] for r in self._db.execute("SELECT DISTINCT doc_id FROM purges")}

    def update(self, row: Row, state: str, code: str = "", *, next_at: float = 0.0, checked: bool = False, receipt=None, attempts: bool = False, event: str | None = None) -> None:
        """Move a row on. A receipt fills the provider's side (purge id, time, index version, stores). An event is appended in the same transaction when the state or code changed."""
        def work(db) -> None:
            args = {"state": state, "code": code, "next_at": next_at, "attempts": row.attempts + (1 if attempts else 0), "checked_at": self.clock() if checked else row.checked_at}
            if receipt is not None:
                args |= {"purge_id": receipt.purge_id, "purged_at": receipt.purged_at, "index_version": receipt.index_version, "stores": json.dumps(dict(receipt.stores)),
                         "backups_expire_on": receipt.backups_expire_on or ""}
            db.execute(f"UPDATE purges SET {', '.join(f'{k}=?' for k in args)} WHERE purge_request_id=? AND provider=?", (*args.values(), row.purge_request_id, row.provider))
            if event or (row.state, row.code) != (state, code):
                self._event(db, (row.doc_id, row.provider, row.purge_request_id), event or state, code)
        self._txn(work)

    def note(self, row: Row, result: str, code: str = "") -> None:
        """An event with no change of state."""
        self._txn(lambda db: self._event(db, (row.doc_id, row.provider, row.purge_request_id), result, code))

    def events(self, doc_id: str | None = None) -> list[dict]:
        with self._lock:
            found = self._db.execute("SELECT seq, ts, doc_id, provider, purge_request_id, result, code FROM purge_events" + (" WHERE doc_id=?" if doc_id else "") + " ORDER BY seq",
                                     (doc_id,) if doc_id else ()).fetchall()
        return [dict(zip(("seq", "ts", "doc_id", "provider", "purge_request_id", "result", "code"), r, strict=True)) for r in found]

    def close(self) -> None:
        self._db.close()
