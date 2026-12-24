"""The purge ledger: one row per (purge request, provider) in its own SQLite file beside the outbox, and an append-only event table.

It is kept apart from the outbox on purpose. The outbox has one row per (document, provider) that the reconciler re-notes on every pass, and its events are
pruned after 30 days. A purge row must survive both. Nothing here is ever deleted: the rows and the events are the audit trail of a destruction, and the
only way to answer "was this purged, by whom, and did every store confirm". Ids, hashes, fixed codes and index versions only: no document text."""
import json
import os
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from synapse import sqlsafe
from synapse.knowledge.answerlog import truncate_wal

PENDING, VERIFIED, COMPLETE, FAILED, MANUAL = "pending", "verified", "complete", "failed", "manual"   # MANUAL: no purge can be sent there, a person removes the document
ADDED, KNOWN, DOC_PURGED = "added", "known", "doc_purged"   # what add() did: wrote the rows, saw this request id before, or found the document already purged by another request
HOST = "(host)"   # the row of the host's own copies (the file and the answers): PENDING until both are done, and the proof that a document is purged when no provider can be sent a purge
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

SELECT = f"SELECT {', '.join(FIELDS)} FROM purges"   # nosec B608 - fixed column names


ROWS = SELECT + " WHERE (? IS NULL OR doc_id=?) AND (? IS NULL OR provider=?) AND (? IS NULL OR purge_request_id=?) ORDER BY requested_at, provider"   # nosec B608 - a constant, every value bound
EVENTS = "SELECT seq, ts, doc_id, provider, purge_request_id, result, code FROM purge_events ORDER BY seq"
EVENTS_OF = "SELECT seq, ts, doc_id, provider, purge_request_id, result, code FROM purge_events WHERE doc_id=? ORDER BY seq"


def stamp(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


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
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))   # it holds who approved a destruction: owner only, and the WAL files take the same mode
        path.chmod(0o600)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA secure_delete=ON")   # a cleared hash is zeroed in the page, not left in free space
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
        db.execute("INSERT INTO purge_events (ts, doc_id, provider, purge_request_id, result, code) VALUES (?,?,?,?,?,?)", (stamp(self.clock()), *row_key, result, code))

    def add(self, doc_id: str, request_id: str, reason: str, approved_by: str, audit_id: str, targets: dict[str, tuple[str, str, str]]) -> str:
        """The request, one row per provider: targets maps a provider to (the record hash it was read with or "" for unread, its first state, the event that says why).
        The check and the write are one transaction, so two requests for one document never both pass: the second is DOC_PURGED."""
        def work(db) -> str:
            if db.execute("SELECT 1 FROM purges WHERE purge_request_id=?", (request_id,)).fetchone():
                return KNOWN
            if db.execute("SELECT 1 FROM purges WHERE doc_id=?", (doc_id,)).fetchone():
                return DOC_PURGED
            for name, (sha, state, note) in {**targets, HOST: ("", PENDING, "")}.items():
                db.execute("INSERT INTO purges (purge_request_id, provider, doc_id, reason, approved_by, audit_id, expected_sha, requested_at, state) VALUES (?,?,?,?,?,?,?,?,?)",
                           (request_id, name, doc_id, reason, approved_by, audit_id, sha, self.clock(), state))
                self._event(db, (doc_id, name, request_id), "requested" if state == PENDING else state)
                if note and note != state:
                    self._event(db, (doc_id, name, request_id), note)   # why this row starts as it does: no hash was checked, or it was not read yet
            return ADDED
        return self._txn(work)

    def rows(self, *, doc_id: str | None = None, provider: str | None = None, request_id: str | None = None) -> list[Row]:
        with self._lock:
            found = self._db.execute(ROWS, (doc_id, doc_id, provider, provider, request_id, request_id)).fetchall()
        return [Row(*r[:16], json.loads(r[16]), r[17]) for r in found]

    def purged(self, doc_id: str) -> bool:
        with self._lock:
            return self._db.execute("SELECT 1 FROM purges WHERE doc_id=? LIMIT 1", (doc_id,)).fetchone() is not None

    def purged_at(self) -> dict[str, str]:
        """doc id -> when the purge was requested, as an RFC 3339 UTC stamp. The providers' own times are on their rows."""
        with self._lock:
            found = self._db.execute("SELECT doc_id, requested_at FROM purges WHERE provider=?", (HOST,)).fetchall()
        return {d: stamp(t) for d, t in found}

    def purged_ids(self) -> set[str]:
        with self._lock:
            return {r[0] for r in self._db.execute("SELECT DISTINCT doc_id FROM purges")}

    def update(self, row: Row, state: str, code: str = "", *, next_at: float = 0.0, checked: bool = False, receipt=None, attempts: bool = False, event: str | None = None,
               sha: str | None = None) -> bool:
        """Move a row on, only if it is still as the caller read it (state and attempts): False when another writer got there first, and nothing is written. A receipt fills the
        provider's side (purge id, time, index version, stores). `sha` replaces the stored record hash. An event is appended in the same transaction when the state or code changed.
        Attempts count up with `attempts`, and start again when the state moves. An erasure drops its record hash once the provider has stopped serving: only the POST needs it."""
        def work(db) -> bool:
            args = {"state": state, "code": code, "next_at": next_at, "attempts": row.attempts + 1 if attempts else (0 if state != row.state else row.attempts),
                    "checked_at": self.clock() if checked else row.checked_at}
            if sha is not None:
                args["expected_sha"] = sha   # never written from a caller's older copy of the row, which may not hold the hash yet
            cleared = sha is None and row.reason == "erasure" and state in (VERIFIED, COMPLETE) and bool(row.expected_sha)   # also a row the old layout wrote with its hash
            if cleared:
                args["expected_sha"] = ""
            if receipt is not None:
                args |= {"purge_id": receipt.purge_id, "purged_at": receipt.purged_at, "index_version": receipt.index_version, "stores": json.dumps(dict(receipt.stores)),
                         "backups_expire_on": receipt.backups_expire_on or ""}
            sql = f"UPDATE purges SET {', '.join(f'{sqlsafe.ident(k, FIELDS)}=?' for k in args)} WHERE purge_request_id=? AND provider=? AND state=? AND attempts=?"   # nosec B608 - fixed column names, values bound
            if db.execute(sql, (*args.values(), row.purge_request_id, row.provider, row.state, row.attempts)).rowcount == 0:
                return False
            key = (row.doc_id, row.provider, row.purge_request_id)
            if event or (row.state, row.code) != (state, code):
                self._event(db, key, event or state, code)
            if cleared:
                self._event(db, key, "sha_cleared")   # the audit shows that the hash of an erased text was dropped, and when
            return True
        done = self._txn(work)
        if done and row.reason == "erasure" and state in (VERIFIED, COMPLETE):
            with self._lock:
                truncate_wal(self._db)   # the old page images in the WAL still hold the hash until they are folded in and the log is cut. A reader that blocks it raises, and the next read-back repeats it
        return done

    def host_done(self, row: Row) -> None:
        """The host's own copies (file and answers) are finished: the HOST row is complete."""
        self.update(row, COMPLETE)

    def has_event(self, row: Row, result: str) -> bool:
        with self._lock:
            return self._db.execute("SELECT 1 FROM purge_events WHERE purge_request_id=? AND provider=? AND result=? LIMIT 1", (row.purge_request_id, row.provider, result)).fetchone() is not None

    def note(self, row: Row, result: str, code: str = "") -> None:
        """An event with no change of state."""
        self._txn(lambda db: self._event(db, (row.doc_id, row.provider, row.purge_request_id), result, code))

    def events(self, doc_id: str | None = None) -> list[dict]:
        with self._lock:
            found = self._db.execute(EVENTS_OF if doc_id else EVENTS, (doc_id,) if doc_id else ()).fetchall()
        return [dict(zip(("seq", "ts", "doc_id", "provider", "purge_request_id", "result", "code"), r, strict=True)) for r in found]

    def close(self) -> None:
        self._db.close()
