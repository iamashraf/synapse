"""The durable record of what is sent where: one row per (document, provider), in a SQLite file in the data volume.

The folders say what should be held; this says what was confirmed, what failed and when to try again. It survives a restart, so a
document approved while the provider was down is still pending afterwards. Ids, hashes, fixed codes and index versions only: no text.

Every write that reports a result is compare-and-set on (op, fingerprint): a slow answer for an older want can never overwrite the row of a
newer one (a withdraw is never turned back into "put synced"). Only note() replaces a row, and the engine calls it under the document lock.

The events table is the audit trail: one hash-chained row per terminal outcome (delivered, withdrawal verified, unrouted, failed), appended in
the same transaction as the row it describes. The console reads it and writes its own audit rows (docs/tech/ground-provider.md)."""
import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from synapse.knowledge.sync.chain import EVENT_FIELDS, GENESIS, chain_hash

PENDING, SYNCED, FAILED, CONFLICT = "pending", "synced", "failed", "conflict"
PENDING_CODE, TIMEOUT_CODE = "pending", "pending_timeout"   # a record an async provider has not finished; the same, given up on
WAITING_CODE, WAITING_TIMEOUT_CODE = "waiting_on_predecessor", "predecessor_timeout"   # a retain edition whose replaced editions are not indexed yet; the same, given up on (a conflict for a person)
SCHEMA = """CREATE TABLE IF NOT EXISTS sync (doc_id TEXT NOT NULL, provider TEXT NOT NULL, op TEXT NOT NULL, fingerprint TEXT NOT NULL,
  state TEXT NOT NULL, code TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0,
  index_version TEXT NOT NULL DEFAULT '', withdrawn_index_version TEXT NOT NULL DEFAULT '', since REAL NOT NULL DEFAULT 0, PRIMARY KEY (doc_id, provider));
CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, doc_id TEXT NOT NULL, provider TEXT NOT NULL, op TEXT NOT NULL,
  result TEXT NOT NULL, code TEXT NOT NULL, sha TEXT NOT NULL, index_version TEXT NOT NULL, withdrawn_index_version TEXT NOT NULL, hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS retain (doc_id TEXT NOT NULL, provider TEXT NOT NULL, keep INTEGER NOT NULL, sent TEXT NOT NULL DEFAULT '[]', PRIMARY KEY (doc_id, provider));
CREATE TABLE IF NOT EXISTS state (k TEXT PRIMARY KEY, v NOT NULL)"""   # v has no column type: a hash made only of digits must stay text
EVENT_SELECT = "SELECT seq, ts, doc_id, provider, op, result, code, sha, index_version, withdrawn_index_version, hash FROM events WHERE seq > ? ORDER BY seq LIMIT ?"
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


class Outbox:
    def __init__(self, path: Path, clock=time.time):
        self._lock = threading.Lock()
        self.clock = clock
        Path(path).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")   # an acknowledged approval's record survives a power cut
        self._db.executescript(SCHEMA)
        if "sent" not in {c[1] for c in self._db.execute("PRAGMA table_info(retain)")}:   # an outbox made before the sent list was kept
            try:
                self._db.execute("ALTER TABLE retain ADD COLUMN sent TEXT NOT NULL DEFAULT '[]'")
            except sqlite3.OperationalError as e:   # another opener added it between the check and here
                if "duplicate column" not in str(e):
                    raise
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
                       "since=CASE WHEN excluded.code IN (?, ?) THEN CASE WHEN sync.since > 0 THEN sync.since ELSE excluded.since END ELSE 0 END",
                       (doc_id, provider, op, fingerprint, state, code, 0 if reset else 1, at, index_version, withdrawn, self.clock() if code in (PENDING_CODE, WAITING_CODE) else 0.0, int(reset),
                        PENDING_CODE, WAITING_CODE))
            if state != PENDING and (before is None or (before[2], before[3]) != (state, code)):
                result = ("withdrawn_verified" if op == "delete" else "delivered") if state == SYNCED else "failed"
                self._event(db, doc_id, provider, op, result, code, fingerprint, index_version, withdrawn)
        self._txn(work)

    def _event(self, db, doc_id, provider, op, result, code, fingerprint, index_version, withdrawn) -> None:
        last = self._head(db)
        ts = datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        event = dict(zip(EVENT_FIELDS, (last[0] + 1, ts, doc_id, provider, op, result, code, fingerprint[:SHA_SHOWN], index_version, withdrawn), strict=True))
        db.execute("INSERT INTO events (seq, ts, doc_id, provider, op, result, code, sha, index_version, withdrawn_index_version, hash) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   (*event.values(), chain_hash(last[1], event)))

    def modes(self, provider: str) -> dict[str, bool]:
        """Edition id -> whether this provider keeps what the edition replaced (True) or tombstones it: decided when the edition was first planned, never again (E20)."""
        return {doc_id: bool(keep) for doc_id, keep in self._run("SELECT doc_id, keep FROM retain WHERE provider=?", (provider,))}

    def set_mode(self, doc_id: str, provider: str, keep: bool) -> None:
        self._run("INSERT OR IGNORE INTO retain (doc_id, provider, keep) VALUES (?,?,?)", (doc_id, provider, int(keep)))

    def sent(self, provider: str) -> dict[str, tuple[str, ...]]:
        """Edition id -> the supersedes list the provider was last sent for it: a provider never takes a shorter one (E7), so it is resent whole, whatever the old editions are now."""
        return {doc_id: tuple(json.loads(ids)) for doc_id, ids in self._run("SELECT doc_id, sent FROM retain WHERE provider=? AND sent != '[]'", (provider,))}

    def set_sent(self, doc_id: str, provider: str, ids: tuple[str, ...]) -> None:
        self._run("UPDATE retain SET sent=? WHERE doc_id=? AND provider=?", (json.dumps(sorted(ids)), doc_id, provider))

    def gave_up(self, doc_id: str, provider: str, op: str, fingerprint: str) -> bool:
        """The row is a conflict because an old edition never became indexed (a person decides), and it is for this want: it stays one, so the console never flips back to pending."""
        row = self.get(doc_id, provider)
        return bool(row and row.state == CONFLICT and row.code == WAITING_TIMEOUT_CODE and row.current(op, fingerprint))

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
        for (name,) in self._run("SELECT DISTINCT provider FROM retain"):
            if name not in providers:
                self._run("DELETE FROM retain WHERE provider=?", (name,))

    def _state(self, db, key: str, default):
        row = db.execute("SELECT v FROM state WHERE k=?", (key,)).fetchone()
        return row[0] if row else default

    def _head(self, db) -> tuple[int, str]:
        """The newest event's number and hash; after a prune emptied the table, the last pruned one's."""
        return db.execute("SELECT seq, hash FROM events ORDER BY seq DESC LIMIT 1").fetchone() or (self._state(db, "pruned_seq", 0), self._state(db, "pruned_hash", GENESIS))

    def events(self, after: int, limit: int) -> list[dict]:
        rows = self._run(EVENT_SELECT, (after, limit))
        return [dict(zip((*EVENT_FIELDS, "hash"), r, strict=True)) for r in rows]

    def events_after(self, after: int, limit: int) -> tuple[list[dict], int, str]:
        """The events past `after`, with the number and hash of the event just before the first one: the link the reader checks. Only acknowledged
        events are pruned, so a reader that asks from before the pruned point gets the retained ones and the pruned anchor."""
        def anchor(db):
            start = max(after, self._state(db, "pruned_seq", 0))
            row = db.execute("SELECT hash FROM events WHERE seq=?", (start,)).fetchone()
            return start, (row[0] if row else self._state(db, "pruned_hash", GENESIS) if start else GENESIS)
        start, prev = self._txn(anchor)
        return self.events(start, limit), start, prev

    def verify_events(self) -> bool:
        """The chain from the first retained event, anchored at the last pruned one: a changed, removed or reordered row breaks it."""
        def anchor(db):
            return self._state(db, "pruned_seq", 0), self._state(db, "pruned_hash", GENESIS)
        n, prev = self._txn(anchor)
        for e in self.events(n, 1 << 30):
            n += 1
            if e["seq"] != n or e["hash"] != chain_hash(prev, e):
                return False
            prev = e["hash"]
        return True

    def acked(self) -> int:
        return self._txn(lambda db: self._state(db, "acked", 0))

    def ack(self, upto: int) -> bool:
        """The console has written its audit rows up to `upto`. The cursor only moves forward, and never past the newest event: one bad
        acknowledgement would otherwise skip every future one. False (nothing changed) when `upto` is beyond it."""
        def work(db) -> bool:
            if upto > self._head(db)[0]:
                return False
            db.execute("INSERT INTO state (k, v) VALUES ('acked', ?) ON CONFLICT(k) DO UPDATE SET v=max(v, excluded.v)", (upto,))
            return True
        return self._txn(work)

    def prune_events(self, retention_s: float) -> int:
        """Delete events that the console has acknowledged and that are older than the retention. The last deleted event's number and hash stay
        as the anchor, so the chain still verifies and the numbers go on. Returns how many were deleted."""
        cutoff = datetime.fromtimestamp(self.clock() - retention_s, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        def work(db) -> int:
            top = db.execute("SELECT MAX(seq) FROM events WHERE seq <= ? AND ts < ?", (self._state(db, "acked", 0), cutoff)).fetchone()[0]
            if top is None:
                return 0
            anchor = db.execute("SELECT hash FROM events WHERE seq=?", (top,)).fetchone()[0]
            deleted = db.execute("DELETE FROM events WHERE seq <= ?", (top,)).rowcount
            db.execute("INSERT INTO state (k, v) VALUES ('pruned_seq', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (top,))
            db.execute("INSERT INTO state (k, v) VALUES ('pruned_hash', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (anchor,))
            return deleted
        return self._txn(work)

    def close(self) -> None:
        self._db.close()
