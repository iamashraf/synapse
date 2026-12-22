"""The durable record of what is sent where: one row per (document, provider), in a SQLite file in the data volume.

The folders say what should be held; this says what was confirmed, what failed and when to try again. It survives a restart, so a
document approved while the provider was down is still pending afterwards. Ids, hashes, fixed codes and index versions only: no text."""
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path

PENDING, SYNCED, FAILED, CONFLICT = "pending", "synced", "failed", "conflict"
SCHEMA = """CREATE TABLE IF NOT EXISTS sync (doc_id TEXT NOT NULL, provider TEXT NOT NULL, op TEXT NOT NULL, fingerprint TEXT NOT NULL,
  state TEXT NOT NULL, code TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0,
  index_version TEXT NOT NULL DEFAULT '', withdrawn_index_version TEXT NOT NULL DEFAULT '', PRIMARY KEY (doc_id, provider))"""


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

    def current(self, op: str, fingerprint: str) -> bool:
        return self.op == op and self.fingerprint == fingerprint


class Outbox:
    def __init__(self, path: Path):
        self._lock = threading.Lock()
        Path(path).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")   # an acknowledged approval's record survives a power cut
        self._db.execute(SCHEMA)
        Path(path).chmod(0o600)

    def _run(self, sql: str, args: tuple = ()) -> list[tuple]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def note(self, doc_id: str, provider: str, op: str, fingerprint: str) -> None:
        """A pending record for what is wanted now. The same want again changes nothing (its attempts and backoff stay); another want replaces it."""
        self._run("INSERT INTO sync (doc_id, provider, op, fingerprint, state) VALUES (?,?,?,?,?) ON CONFLICT(doc_id, provider) DO UPDATE SET "
                  "op=excluded.op, fingerprint=excluded.fingerprint, state=excluded.state, code='', attempts=0, next_at=0, index_version='', withdrawn_index_version='' "
                  "WHERE sync.op != excluded.op OR sync.fingerprint != excluded.fingerprint", (doc_id, provider, op, fingerprint, PENDING))

    def synced(self, doc_id: str, provider: str, op: str, fingerprint: str, index_version: str, withdrawn_index_version: str = "") -> None:
        self._set(doc_id, provider, op, fingerprint, SYNCED, "", 0.0, index_version, withdrawn_index_version, reset=True)

    def retry(self, doc_id: str, provider: str, op: str, fingerprint: str, code: str, at: float) -> None:
        """Pending again: one more attempt counted, the next not before `at`."""
        self._set(doc_id, provider, op, fingerprint, PENDING, code, at)

    def failed(self, doc_id: str, provider: str, op: str, fingerprint: str, code: str, at: float, conflict: bool = False) -> None:
        """The provider refused this document: a person has to look. It is tried again at `at` in case the provider's rules changed."""
        self._set(doc_id, provider, op, fingerprint, CONFLICT if conflict else FAILED, code, at)

    def _set(self, doc_id, provider, op, fingerprint, state, code, at, index_version="", withdrawn="", reset=False) -> None:
        self._run("INSERT INTO sync (doc_id, provider, op, fingerprint, state, code, attempts, next_at, index_version, withdrawn_index_version) "
                  "VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(doc_id, provider) DO UPDATE SET op=excluded.op, fingerprint=excluded.fingerprint, "
                  "state=excluded.state, code=excluded.code, next_at=excluded.next_at, "
                  "attempts=CASE WHEN ? OR sync.op != excluded.op OR sync.fingerprint != excluded.fingerprint THEN 0 ELSE sync.attempts + 1 END, "
                  "index_version=CASE WHEN excluded.index_version != '' THEN excluded.index_version ELSE sync.index_version END, "
                  "withdrawn_index_version=CASE WHEN excluded.withdrawn_index_version != '' THEN excluded.withdrawn_index_version ELSE sync.withdrawn_index_version END",
                  (doc_id, provider, op, fingerprint, state, code, 0 if reset else 1, at, index_version, withdrawn, int(reset)))

    def get(self, doc_id: str, provider: str) -> Row | None:
        rows = self._run("SELECT * FROM sync WHERE doc_id=? AND provider=?", (doc_id, provider))
        return Row(*rows[0]) if rows else None

    def rows(self, doc_id: str | None = None) -> list[Row]:
        rows = self._run("SELECT * FROM sync WHERE doc_id=? ORDER BY doc_id, provider", (doc_id,)) if doc_id else self._run("SELECT * FROM sync ORDER BY doc_id, provider")
        return [Row(*r) for r in rows]

    def drop(self, doc_id: str, provider: str) -> None:
        self._run("DELETE FROM sync WHERE doc_id=? AND provider=?", (doc_id, provider))

    def close(self) -> None:
        self._db.close()
