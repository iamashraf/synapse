"""The durable record of what is sent where: one row per (document, provider), in a SQLite file in the data volume.

The folders say what should be held; this says what was confirmed, what failed and when to try again. It survives a restart, so a
document approved while the provider was down is still pending afterwards. Ids, hashes, fixed codes and index versions only: no text.

Every write that reports a result is compare-and-set on (op, fingerprint): a slow answer for an older want can never overwrite the row of a
newer one (a withdraw is never turned back into "put synced"). Only note() replaces a row, and the engine calls it under the document lock.

The events table is the audit trail: one hash-chained row per terminal outcome (delivered, withdrawal verified, unrouted, failed), appended in
the same transaction as the row it describes. The console reads it and writes its own audit rows (docs/tech/ground-provider.md)."""
import hashlib
import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

PENDING, SYNCED, FAILED, CONFLICT = "pending", "synced", "failed", "conflict"
PENDING_CODE, TIMEOUT_CODE = "pending", "pending_timeout"   # a record an async provider has not finished; the same, given up on
SCHEMA = """CREATE TABLE IF NOT EXISTS sync (doc_id TEXT NOT NULL, provider TEXT NOT NULL, op TEXT NOT NULL, fingerprint TEXT NOT NULL,
  state TEXT NOT NULL, code TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0,
  index_version TEXT NOT NULL DEFAULT '', withdrawn_index_version TEXT NOT NULL DEFAULT '', since REAL NOT NULL DEFAULT 0, PRIMARY KEY (doc_id, provider));
CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, doc_id TEXT NOT NULL, provider TEXT NOT NULL, op TEXT NOT NULL,
  result TEXT NOT NULL, code TEXT NOT NULL, sha TEXT NOT NULL, index_version TEXT NOT NULL, withdrawn_index_version TEXT NOT NULL, hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v INTEGER NOT NULL)"""
EVENT_FIELDS = ("seq", "ts", "doc_id", "provider", "op", "result", "code", "sha", "index_version", "withdrawn_index_version")
EVENT_SELECT = "SELECT seq, ts, doc_id, provider, op, result, code, sha, index_version, withdrawn_index_version, hash FROM events WHERE seq > ? ORDER BY seq LIMIT ?"
GENESIS = "0" * 64
SHA_SHOWN = 16


@dataclass(frozen=True)
class Row:
    doc_id: str
    provider: str
    op: str
    fingerprint: str
    state: str
    code: str
    attempts: int
    next_at: float
    index_version: str
    withdrawn_index_version: str
    since: float   # when an async provider first left it pending; 0 when it is not

    def current(self, op: str, fingerprint: str) -> bool:
        return self.op == op and self.fingerprint == fingerprint


def _chain(prev: str, event: dict) -> str:
    return hashlib.sha256((prev + json.dumps([event[f] for f in EVENT_FIELDS], separators=(",", ":"))).encode()).hexdigest()


class Outbox:
    def __init__(self, path: Path, clock=time.time):
        self._lock = threading.Lock()
        self.clock = clock
        Path(path).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")   # an acknowledged approval's record survives a power cut
        self._db.executescript(SCHEMA)
        Path(path).chmod(0o600)

    def _run(self, sql: str, args: tuple = ()) -> list[tuple]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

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

    def note(self, doc_id: str, provider: str, op: str, fingerprint: str) -> None:
        """A pending record for what is wanted now. The same want again changes nothing (its attempts and backoff stay); another want replaces it."""
        self._run("INSERT INTO sync (doc_id, provider, op, fingerprint, state) VALUES (?,?,?,?,?) ON CONFLICT(doc_id, provider) DO UPDATE SET "
                  "op=excluded.op, fingerprint=excluded.fingerprint, state=excluded.state, code='', attempts=0, next_at=0, index_version='', "
                  "withdrawn_index_version='', since=0 WHERE sync.op != excluded.op OR sync.fingerprint != excluded.fingerprint",
                  (doc_id, provider, op, fingerprint, PENDING))

    def synced(self, doc_id: str, provider: str, op: str, fingerprint: str, index_version: str, withdrawn_index_version: str = "") -> None:
        self._set(doc_id, provider, op, fingerprint, SYNCED, "", 0.0, index_version, withdrawn_index_version, reset=True)

    def retry(self, doc_id: str, provider: str, op: str, fingerprint: str, code: str, at: float) -> None:
        """Pending again: one more attempt counted, the next not before `at`. Code "pending" is an async provider still working: its age is kept."""
        self._set(doc_id, provider, op, fingerprint, PENDING, code, at)

    def failed(self, doc_id: str, provider: str, op: str, fingerprint: str, code: str, at: float, conflict: bool = False) -> None:
        """The provider refused this document: a person has to look. It is tried again at `at` in case the provider's rules changed."""
        self._set(doc_id, provider, op, fingerprint, CONFLICT if conflict else FAILED, code, at)

    def _set(self, doc_id, provider, op, fingerprint, state, code, at, index_version="", withdrawn="", reset=False) -> None:
        def work(db):
            before = db.execute("SELECT op, fingerprint, state, code FROM sync WHERE doc_id=? AND provider=?", (doc_id, provider)).fetchone()
            if before and (before[0], before[1]) != (op, fingerprint):
                return   # the row is for a newer want: this result is stale
            db.execute("INSERT INTO sync (doc_id, provider, op, fingerprint, state, code, attempts, next_at, index_version, withdrawn_index_version, since) "
                       "VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(doc_id, provider) DO UPDATE SET state=excluded.state, code=excluded.code, next_at=excluded.next_at, "
                       "attempts=CASE WHEN ? THEN 0 ELSE sync.attempts + 1 END, "
                       "index_version=CASE WHEN excluded.index_version != '' THEN excluded.index_version ELSE sync.index_version END, "
                       "withdrawn_index_version=CASE WHEN excluded.withdrawn_index_version != '' THEN excluded.withdrawn_index_version ELSE sync.withdrawn_index_version END, "
                       "since=CASE WHEN excluded.code = ? THEN CASE WHEN sync.since > 0 THEN sync.since ELSE excluded.since END "
                       "WHEN excluded.code = ? THEN sync.since ELSE 0 END",
                       (doc_id, provider, op, fingerprint, state, code, 0 if reset else 1, at, index_version, withdrawn, self.clock() if code == PENDING_CODE else 0.0, int(reset), PENDING_CODE, TIMEOUT_CODE))
            if state != PENDING and (before is None or (before[2], before[3]) != (state, code)):
                result = ("withdrawn_verified" if op == "delete" else "delivered") if state == SYNCED else "failed"
                self._event(db, doc_id, provider, op, result, code, fingerprint, index_version, withdrawn)
        self._txn(work)

    def _event(self, db, doc_id, provider, op, result, code, fingerprint, index_version, withdrawn) -> None:
        last = db.execute("SELECT seq, hash FROM events ORDER BY seq DESC LIMIT 1").fetchone() or (0, GENESIS)
        ts = datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        event = dict(zip(EVENT_FIELDS, (last[0] + 1, ts, doc_id, provider, op, result, code, fingerprint[:SHA_SHOWN], index_version, withdrawn), strict=True))
        db.execute("INSERT INTO events (seq, ts, doc_id, provider, op, result, code, sha, index_version, withdrawn_index_version, hash) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   (*event.values(), _chain(last[1], event)))

    def get(self, doc_id: str, provider: str) -> Row | None:
        rows = self._run("SELECT * FROM sync WHERE doc_id=? AND provider=?", (doc_id, provider))
        return Row(*rows[0]) if rows else None

    def rows(self) -> list[Row]:
        return [Row(*r) for r in self._run("SELECT * FROM sync ORDER BY doc_id, provider")]

    def drop(self, doc_id: str, provider: str, index_version: str = "") -> None:
        """The provider no longer holds the document (it left the route): the row goes, and the event says so."""
        def work(db):
            if db.execute("DELETE FROM sync WHERE doc_id=? AND provider=?", (doc_id, provider)).rowcount:
                self._event(db, doc_id, provider, "unroute", "unrouted", "", "", index_version, "")
        self._txn(work)

    def prune(self, providers: set[str]) -> None:
        """Rows of providers that are no longer in the grounding file: nothing will ever send them."""
        for (name,) in self._run("SELECT DISTINCT provider FROM sync"):
            if name not in providers:
                self._run("DELETE FROM sync WHERE provider=?", (name,))

    def events(self, after: int, limit: int) -> list[dict]:
        rows = self._run(EVENT_SELECT, (after, limit))
        return [dict(zip((*EVENT_FIELDS, "hash"), r, strict=True)) for r in rows]

    def verify_events(self) -> bool:
        """The chain from the first event: a changed, removed or reordered row breaks it."""
        prev = GENESIS
        for n, e in enumerate(self.events(0, 1 << 30), 1):
            if e["seq"] != n or e["hash"] != _chain(prev, e):
                return False
            prev = e["hash"]
        return True

    def acked(self) -> int:
        rows = self._run("SELECT v FROM meta WHERE k='acked'")
        return rows[0][0] if rows else 0

    def ack(self, upto: int) -> None:
        """The console has written its audit rows up to `upto`. The cursor only moves forward."""
        self._run("INSERT INTO meta (k, v) VALUES ('acked', ?) ON CONFLICT(k) DO UPDATE SET v=max(v, excluded.v)", (upto,))

    def close(self) -> None:
        self._db.close()
