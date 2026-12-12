"""Studio store: one SQLite file. Drafts are mutable with a revision; versions are immutable and hashed."""
import base64
import binascii
import json
import re
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Generic, TypeVar

from synapse.envcfg import env_setting
from synapse.studio.approval import ApprovalRow
from synapse.studio.blocks.common import NAME, VERSION, canonical_json, version_sha
from synapse.versioned import utcnow

KINDS = ("tool", "guardrail", "policy", "template", "agent", "flow", "binding", "sensitivity")
MAX_BODY_BYTES = 64 * 1024
MAX_PAGE = 100
_CURSOR = re.compile(r"[A-Za-z0-9_-]{1,64}")
T = TypeVar("T")


@dataclass(frozen=True)
class Draft:
    kind: str
    name: str
    rev: int
    body: dict
    updated_by: str
    updated_at: str
    last_validation: dict | None
    editors: tuple[str, ...] = ()


@dataclass(frozen=True)
class Version:
    kind: str
    name: str
    version: str
    parent: str | None
    sha256: str
    body: dict
    locks: dict | None
    compiled_sha256: str | None
    state: str
    retired_reason: str | None
    disabled: bool
    created_by: str
    created_at: str
    editors: tuple[str, ...] = ()
    regate: bool = False  # active but out of the bundle until a new gate passes (a raised tool tier broke its entry tier)


@dataclass(frozen=True)
class Page(Generic[T]):
    items: tuple[T, ...]
    next: str | None


@dataclass(frozen=True)
class Gate:
    kind: str
    name: str
    version: str
    status: str
    version_sha: str
    report_sha: str
    report: dict
    catalogue_sha256: str | None
    floor_sha256: str | None
    packs_sha256: str | None
    at: str


@dataclass(frozen=True)
class Transition:
    seq: int
    kind: str
    name: str
    version: str
    from_state: str | None
    to_state: str
    op: str
    actor: str
    reason: str | None
    at: str


@dataclass(frozen=True)
class TestPointer:
    __test__ = False
    version: str
    sha256: str
    promoted_by: str
    at: str


class RevConflict(Exception):
    def __init__(self, current_rev: int):
        super().__init__(f"stale revision, current is {current_rev}")
        self.current_rev = current_rev


class StoreError(Exception):
    """code: not_found, exists, limit, immutable, state, invalid"""

    def __init__(self, code: str, message: str = ""):
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code


# Append-only. Entry N upgrades a database at schema_version N-1 to N; each runs inside one transaction at open.
def _script(name: str) -> Callable[[sqlite3.Connection], None]:
    return lambda db: db.executescript(Path(__file__).with_name(name).read_text())


MIGRATIONS: list[Callable[[sqlite3.Connection], None]] = [_script(f) for f in ("schema.sql", *(f"schema_v{n}.sql" for n in range(2, 14)))]


def max_attempts() -> int:
    """How many times a lapsed job is claimed before it is failed: a worker that dies on a job must not repeat it forever."""
    return env_setting("STUDIO_CLAIM_ATTEMPTS", "3", int, 1, 10)


def _j(data) -> str | None:
    return None if data is None else canonical_json(data).decode()


def _check(kind: str | None = None, name: str | None = None, version: str | None = None) -> None:
    if kind is not None and kind not in KINDS:
        raise StoreError("invalid", "kind")
    if name is not None and not NAME.fullmatch(name):
        raise StoreError("invalid", "name")
    if version is not None and not VERSION.fullmatch(version):
        raise StoreError("invalid", "version")


def _body_text(body: dict) -> str:
    if not isinstance(body, dict):
        raise StoreError("invalid", "body")
    text = canonical_json(body)
    if len(text) > MAX_BODY_BYTES:
        raise StoreError("limit", "body over 64 KiB")
    return text.decode()


def _cursor_key(after: str, pattern: re.Pattern) -> str:
    try:
        if not _CURSOR.fullmatch(after):
            raise ValueError
        key = base64.urlsafe_b64decode(after + "=" * (-len(after) % 4)).decode("ascii")
    except (ValueError, binascii.Error):
        raise StoreError("not_found", "cursor") from None
    if not pattern.fullmatch(key):
        raise StoreError("not_found", "cursor")
    return key


def _cursor(key: str) -> str:
    return base64.urlsafe_b64encode(key.encode()).decode().rstrip("=")


def _draft(r) -> Draft:
    return Draft(r[0], r[1], r[2], json.loads(r[3]), r[4], r[5], json.loads(r[6]) if r[6] else None, tuple(json.loads(r[7])))


def _version(r) -> Version:
    return Version(r[0], r[1], r[2], r[3], r[4], json.loads(r[5]), json.loads(r[6]) if r[6] else None, r[7], r[8],
                   r[9], bool(r[10]), r[11], r[12], tuple(json.loads(r[13])), bool(r[14]))


_DRAFT_COLS = "kind, name, rev, body, updated_by, updated_at, last_validation, editors"
_VERSION_COLS = ("kind, name, version, parent, sha256, body, locks, compiled_sha256, state, retired_reason, disabled, "
                 "created_by, created_at, editors, regate")


class Store:
    def __init__(self, path: Path, *, clock: Callable[[], datetime] = utcnow):
        self._clock = clock
        self._lock = threading.RLock()
        self._in_tx = False
        self._db = sqlite3.connect(path, autocommit=True, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.execute("PRAGMA busy_timeout=5000")
        self._migrate()

    def close(self) -> None:
        self._db.close()

    def _now(self) -> str:
        return self._clock().isoformat()

    def _migrate(self) -> None:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                have = self._db.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone()
                row = self._db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone() if have else None
                applied = int(row[0]) if row else 0
                if applied > len(MIGRATIONS):
                    raise StoreError("state", f"database schema {applied} is newer than this code")
                for n in range(applied, len(MIGRATIONS)):
                    MIGRATIONS[n](self._db)
                    self._db.execute("INSERT INTO meta VALUES ('schema_version', ?) "
                                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(n + 1),))
                self._db.execute("COMMIT")
            except BaseException:
                if self._db.in_transaction:  # SQLite may have rolled back already: a second ROLLBACK would raise and hide the real error
                    self._db.execute("ROLLBACK")
                raise

    def _write(self, fn):
        with self._lock:
            if self._in_tx:
                return fn()
            self._db.execute("BEGIN IMMEDIATE")
            self._in_tx = True
            try:
                out = fn()
                self._db.execute("COMMIT")
                return out
            except BaseException:
                if self._db.in_transaction:  # SQLite may have rolled back already: a second ROLLBACK would raise and hide the real error
                    self._db.execute("ROLLBACK")
                raise
            finally:
                self._in_tx = False

    def transaction(self, fn: Callable[[], T]) -> T:
        """Run fn in one BEGIN IMMEDIATE transaction: it commits when fn returns and rolls back when fn raises."""
        return self._write(fn)

    def _rev(self, kind: str, name: str) -> int | None:
        r = self._db.execute("SELECT rev FROM drafts WHERE kind=? AND name=?", (kind, name)).fetchone()
        return r[0] if r else None

    def create_draft(self, kind: str, name: str, body: dict, *, actor: str, reopen: bool = False,
                     also_editors: tuple[str, ...] = ()) -> Draft:
        """reopen: the name may already have versions (its draft was deleted); a draft that exists is still refused."""
        _check(kind, name)
        text = _body_text(body)

        def go() -> Draft:
            taken = self._db.execute("SELECT 1 FROM drafts WHERE kind=? AND name=? UNION ALL "
                                     "SELECT 1 FROM versions WHERE kind=? AND name=? AND ?=0",
                                     (kind, name, kind, name, int(reopen))).fetchone()
            if taken:
                raise StoreError("exists", f"{kind} {name}")
            self._db.execute(f"INSERT INTO drafts ({_DRAFT_COLS}) VALUES (?,?,1,?,?,?,NULL,?)",
                             (kind, name, text, actor, self._now(), _j(sorted({actor, *also_editors}))))
            return self.get_draft(kind, name)

        return self._write(go)

    def put_draft(self, kind: str, name: str, body: dict, *, expected_rev: int, actor: str,
                  also_editors: tuple[str, ...] = ()) -> Draft:
        _check(kind, name)
        text = _body_text(body)

        def go() -> Draft:
            cur = self._rev(kind, name)
            if cur is None:
                raise StoreError("not_found", f"{kind} {name}")
            if cur != expected_rev:
                raise RevConflict(cur)
            d = self.get_draft(kind, name)  # a pre-v4 draft (no editors) keeps its last writer: the copier does not erase the original
            editors = sorted({*d.editors, actor, *also_editors, *(() if d.editors else (d.updated_by,))})
            self._db.execute("UPDATE drafts SET rev=rev+1, body=?, updated_by=?, updated_at=?, last_validation=NULL, "
                             "editors=? WHERE kind=? AND name=?", (text, actor, self._now(), _j(editors), kind, name))
            return self.get_draft(kind, name)

        return self._write(go)

    def get_draft(self, kind: str, name: str) -> Draft | None:
        _check(kind, name)
        with self._lock:
            r = self._db.execute(f"SELECT {_DRAFT_COLS} FROM drafts WHERE kind=? AND name=?", (kind, name)).fetchone()
        return _draft(r) if r else None

    def delete_draft(self, kind: str, name: str, *, expected_rev: int, actor: str) -> None:
        _check(kind, name)

        def go() -> None:
            cur = self._rev(kind, name)
            if cur is None:
                raise StoreError("not_found", f"{kind} {name}")
            if cur != expected_rev:
                raise RevConflict(cur)
            self._db.execute("DELETE FROM drafts WHERE kind=? AND name=?", (kind, name))

        self._write(go)

    def _page(self, sql: str, args: tuple, after: str | None, limit: int, pattern: re.Pattern, key_col: str,
              make) -> Page:
        limit = max(1, min(MAX_PAGE, limit))
        cond, extra = "", ()
        if after is not None:
            cond, extra = f" AND {key_col} > ?", (_cursor_key(after, pattern),)
        with self._lock:
            rows = self._db.execute(f"{sql}{cond} ORDER BY {key_col} LIMIT ?", (*args, *extra, limit + 1)).fetchall()
        items = tuple(make(r) for r in rows[:limit])
        more = len(rows) > limit
        return Page(items, _cursor(getattr(items[-1], key_col)) if more else None)

    def list_drafts(self, kind: str, *, after: str | None, limit: int) -> Page[Draft]:
        _check(kind)
        return self._page(f"SELECT {_DRAFT_COLS} FROM drafts WHERE kind=?", (kind,), after, limit, NAME, "name", _draft)

    def add_version(self, kind: str, name: str, body: dict, *, parent: str | None, locks: dict | None,
                    compiled_sha256: str | None, actor: str, editors: tuple[str, ...] = ()) -> Version:
        _check(kind, name, parent)
        text, locks_text = _body_text(body), _j(locks)
        sha = version_sha(body, locks)

        def go() -> Version:
            n = self._db.execute("SELECT count(*) FROM versions WHERE kind=? AND name=?", (kind, name)).fetchone()[0] + 1
            if n > 999:
                raise StoreError("limit", "version v999 is the last")
            ver = f"v{n:03d}"
            self._db.execute(f"INSERT INTO versions ({_VERSION_COLS}) VALUES (?,?,?,?,?,?,?,?,'candidate',NULL,0,?,?,?,0)",
                             (kind, name, ver, parent, sha, text, locks_text, compiled_sha256, actor, self._now(),
                              _j(sorted({actor, *editors}))))
            return self.get_version(kind, name, ver)

        return self._write(go)

    def get_version(self, kind: str, name: str, version: str) -> Version | None:
        _check(kind, name, version)
        with self._lock:
            r = self._db.execute(f"SELECT {_VERSION_COLS} FROM versions WHERE kind=? AND name=? AND version=?",
                                 (kind, name, version)).fetchone()
        return _version(r) if r else None

    def list_versions(self, kind: str, name: str, *, after: str | None, limit: int) -> Page[Version]:
        _check(kind, name)
        return self._page(f"SELECT {_VERSION_COLS} FROM versions WHERE kind=? AND name=?", (kind, name), after, limit,
                          VERSION, "version", _version)

    def latest_version(self, kind: str, name: str) -> Version | None:
        _check(kind, name)
        with self._lock:
            r = self._db.execute(f"SELECT {_VERSION_COLS} FROM versions WHERE kind=? AND name=? ORDER BY version DESC LIMIT 1",
                                 (kind, name)).fetchone()
        return _version(r) if r else None

    def active_version(self, kind: str, name: str) -> Version | None:
        _check(kind, name)
        with self._lock:
            r = self._db.execute(f"SELECT {_VERSION_COLS} FROM versions WHERE kind=? AND name=? AND state='active'",
                                 (kind, name)).fetchone()
        return _version(r) if r else None

    def all_active(self) -> list[Version]:
        with self._lock:
            rows = self._db.execute(f"SELECT {_VERSION_COLS} FROM versions WHERE state='active' ORDER BY kind, name").fetchall()
        return [_version(r) for r in rows]

    def disabled_versions(self) -> list[tuple[str, str, str]]:
        with self._lock:
            return [tuple(r) for r in self._db.execute(
                "SELECT kind, name, version FROM versions WHERE disabled=1 ORDER BY kind, name, version")]

    def idem_claim(self, scope: str, key: str, body_sha: str, at: float, *, since: float, pending_since: float) -> tuple[str, int, str] | None:
        """Claim a key for a request about to run: None when this caller now owns it, else the kept (body_sha, status,
        response json); status 0 is a claim whose request has not finished. An entry older than `since`, and a claim
        older than `pending_since` (its process died mid-request), are deleted first."""
        with self._lock:
            self._db.execute("DELETE FROM idempotency WHERE at < ? OR (status=0 AND at < ?)", (since, pending_since))
            if self._db.execute("INSERT OR IGNORE INTO idempotency VALUES (?, ?, ?, 0, '', ?)",
                                (scope, key, body_sha, at)).rowcount:
                return None
            r = self._db.execute("SELECT body_sha, status, response FROM idempotency WHERE scope=? AND key=?",
                                 (scope, key)).fetchone()
        return (r[0], r[1], r[2])

    def idem_finish(self, scope: str, key: str, status: int, response: str) -> None:
        with self._lock:
            self._db.execute("UPDATE idempotency SET status=?, response=? WHERE scope=? AND key=?", (status, response, scope, key))

    def idem_drop(self, scope: str, key: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM idempotency WHERE scope=? AND key=? AND status=0", (scope, key))

    def meta_get(self, key: str) -> str | None:
        with self._lock:
            r = self._db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r[0] if r else None

    def meta_set(self, key: str, value: str) -> None:
        with self._lock:
            self._db.execute("INSERT INTO meta VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                             (key, value))

    def meta_add(self, key: str, n: int) -> None:
        """Add n to an integer meta value in one statement, so two processes on one file cannot lose an update."""
        with self._lock:
            self._db.execute("INSERT INTO meta VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=CAST(CAST(value AS INTEGER)+? AS TEXT)",
                             (key, str(n), n))

    def meta_incr(self, key: str) -> int:
        with self._lock:
            n = int(self.meta_get(key) or 0) + 1
            self.meta_set(key, str(n))
        return n

    def set_validation(self, kind: str, name: str, rev: int, result: dict) -> None:
        _check(kind, name)
        with self._lock:
            self._db.execute("UPDATE drafts SET last_validation=? WHERE kind=? AND name=? AND rev=?",
                             (_j(result), kind, name, rev))

    def set_state(self, kind: str, name: str, version: str, state: str, reason: str | None) -> Version:
        _check(kind, name, version)
        with self._lock:
            n = self._db.execute("UPDATE versions SET state=?, retired_reason=? WHERE kind=? AND name=? AND version=?",
                                 (state, reason, kind, name, version)).rowcount
            if not n:
                raise StoreError("not_found", f"{kind} {name} {version}")
        return self.get_version(kind, name, version)

    def set_regate(self, kind: str, name: str, version: str, flag: bool) -> None:
        _check(kind, name, version)
        with self._lock:
            self._db.execute("UPDATE versions SET regate=? WHERE kind=? AND name=? AND version=?",
                             (int(flag), kind, name, version))

    def set_disabled(self, kind: str, name: str, version: str) -> Version:
        """There is no way back: a disabled version is cleared only by cloning it into a new draft."""
        _check(kind, name, version)
        with self._lock:
            self._db.execute("UPDATE versions SET disabled=1 WHERE kind=? AND name=? AND version=?", (kind, name, version))
        return self.get_version(kind, name, version)

    def put_gate(self, kind: str, name: str, version: str, *, status: str, version_sha: str, report_sha: str,
                 report: dict, catalogue_sha256: str | None, floor_sha256: str | None, packs_sha256: str | None) -> None:
        """Any write resets the claim count; only a claim of a waiting gate sets it again (gate_claimed)."""
        _check(kind, name, version)
        text = _body_text(report)

        def go() -> None:
            self._db.execute("INSERT INTO gates (kind, name, version, status, version_sha, report_sha, report, catalogue_sha256, "
                             "floor_sha256, packs_sha256, at) VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(kind, name, version) DO UPDATE SET "
                             "attempts=0, status=excluded.status, version_sha=excluded.version_sha, report_sha=excluded.report_sha, "
                             "report=excluded.report, catalogue_sha256=excluded.catalogue_sha256, "
                             "floor_sha256=excluded.floor_sha256, packs_sha256=excluded.packs_sha256, at=excluded.at",
                             (kind, name, version, status, version_sha, report_sha, text, catalogue_sha256, floor_sha256,
                              packs_sha256, self._now()))

        self._write(go)

    def get_gate(self, kind: str, name: str, version: str) -> Gate | None:
        _check(kind, name, version)
        with self._lock:
            r = self._db.execute("SELECT kind, name, version, status, version_sha, report_sha, report, catalogue_sha256, "
                                 "floor_sha256, packs_sha256, at FROM gates WHERE kind=? AND name=? AND version=?",
                                 (kind, name, version)).fetchone()
        return Gate(*r[:6], json.loads(r[6]), *r[7:]) if r else None

    def gate_attempts(self, kind: str, name: str, version: str) -> int:
        with self._lock:
            r = self._db.execute("SELECT attempts FROM gates WHERE kind=? AND name=? AND version=?", (kind, name, version)).fetchone()
        return r[0] if r else 0

    @property
    def clock(self) -> Callable[[], datetime]:
        return self._clock

    def lapsed(self, lease: timedelta) -> str:
        """The stamp before which a running row's lease has lapsed: the one cut-off every queue's claim uses."""
        return (self._clock() - lease).isoformat()

    def job_get(self, jid: str) -> tuple | None:
        """(id, session, message_id, status, attempts) of a studio_jobs row."""
        with self._lock:
            return self._db.execute("SELECT id, session, message_id, status, attempts FROM studio_jobs WHERE id=?",
                                    (jid,)).fetchone()

    def job_of_message(self, session: str, message_id: int) -> str | None:
        with self._lock:
            r = self._db.execute("SELECT id FROM studio_jobs WHERE session=? AND message_id=?", (session, message_id)).fetchone()
        return r[0] if r else None

    def job_insert(self, jid: str, session: str, message_id: int, kind: str, now: str) -> None:
        with self._lock:
            self._db.execute("INSERT INTO studio_jobs (id, session, message_id, kind, status, created_at, updated_at) "
                             "VALUES (?,?,?,?,'queued',?,?)", (jid, session, message_id, kind, now, now))

    def job_running(self, session: str) -> bool:
        with self._lock:
            return self._db.execute("SELECT 1 FROM studio_jobs WHERE session=? AND status='running'",
                                    (session,)).fetchone() is not None

    def job_set_status(self, jid: str, status: str, now: str) -> None:
        with self._lock:
            self._db.execute("UPDATE studio_jobs SET status=?, updated_at=? WHERE id=?", (status, now, jid))

    def claim(self, table: str, where: str, args: tuple, now: str, lapsed: str, *, cols: str = "rowid",
              stamp: str = "at", failed: str = "failed") -> tuple[list[tuple], tuple | None]:
        """Claim the oldest waiting row of `table` that `where` keeps: queued, or running with `stamp` older than `lapsed`.
        A lapsed row already claimed max_attempts() times is set to `failed` instead. Returns (dead, got): `dead` is the `cols` of
        the rows failed now; `got` is (attempt number, *cols) of the claimed row, or None when nothing waits. The attempt number
        is the claim's fencing token: a later claim of the row makes it larger. `table`, `where`, `cols`, `stamp` are code, never input."""
        with self._lock:
            dead = self._db.execute(f"UPDATE {table} SET status=?, {stamp}=? WHERE {where} AND status='running' AND {stamp} < ? "
                                    f"AND attempts >= ? RETURNING {cols}", (failed, now, *args, lapsed, max_attempts())).fetchall()
            got = self._db.execute(f"UPDATE {table} SET status='running', attempts=attempts+1, {stamp}=? WHERE rowid=(SELECT rowid FROM "
                                   f"{table} WHERE {where} AND (status='queued' OR (status='running' AND {stamp} < ?)) "
                                   f"ORDER BY {stamp}, rowid LIMIT 1) RETURNING attempts, {cols}", (now, *args, lapsed)).fetchone()
        return dead, got

    def renew_gate(self, kind: str, name: str, version: str, attempt: int) -> bool:
        """A worker is still running this gate's eval: restart its lease. False when the gate is not running, or was claimed
        again (`attempt` is the number its claim got)."""
        with self._lock:
            return self._db.execute("UPDATE gates SET at=? WHERE kind=? AND name=? AND version=? AND status='running' AND attempts=?",
                                    (self._now(), kind, name, version, attempt)).rowcount == 1

    def waiting_agent_gates(self, lapsed: str) -> list[tuple[str, str]]:
        """Agent gates queued for a model eval, and running ones older than `lapsed`, oldest first."""
        with self._lock:
            return self._db.execute("SELECT name, version FROM gates WHERE kind='agent' AND (status='queued' OR "
                                    "(status='running' AND at < ?)) ORDER BY at, rowid", (lapsed,)).fetchall()

    def put_proposal_request(self, name: str, findings: list[str], requested_by: str, lapsed: str) -> bool:
        """Queue findings for `name`; False while one is queued, or running and not older than `lapsed`."""
        _check("agent", name)
        with self._lock:
            open_ = self._db.execute("SELECT 1 FROM proposal_requests WHERE name=? AND (status='queued' OR "
                                     "(status='running' AND at >= ?))", (name, lapsed)).fetchone()
            if open_:
                return False
            self._db.execute("INSERT OR REPLACE INTO proposal_requests (name, findings, requested_by, status, at) VALUES (?,?,?,'queued',?)",
                             (name, json.dumps(findings), requested_by, self._now()))
            return True

    def waiting_proposal_request(self, lapsed: str) -> str | None:
        """The agent of the oldest request `claim_proposal_request` would claim, or None."""
        with self._lock:
            r = self._db.execute("SELECT name FROM proposal_requests WHERE status='queued' OR (status='running' AND at < ?) "
                                 "ORDER BY at, rowid LIMIT 1", (lapsed,)).fetchone()
        return r[0] if r else None

    def claim_proposal_request(self, lapsed: str) -> tuple[str, list[str]] | None:
        """The oldest queued request (or a running one older than `lapsed`), marked running; see `claim`."""
        _, got = self.claim("proposal_requests", "1=1", (), self._now(), lapsed, cols="name, findings")
        return (got[1], json.loads(got[2])) if got else None

    def finish_proposal_request(self, name: str, status: str) -> bool:
        """running -> done or failed; False when that request is not running."""
        _check("agent", name)
        with self._lock:
            return self._db.execute("UPDATE proposal_requests SET status=?, at=? WHERE name=? AND status='running'",
                                    (status, self._now(), name)).rowcount == 1

    def add_approval(self, kind: str, name: str, version: str, row: ApprovalRow) -> None:
        _check(kind, name, version)
        with self._lock:
            self._db.execute("INSERT INTO approvals (kind, name, version, approver, channel, decision, at, stepup_at, "
                             "version_sha, gate_sha) VALUES (?,?,?,?,?,?,?,?,?,?)",
                             (kind, name, version, row.approver, row.channel, row.decision, row.at, row.stepup_at,
                              row.version_sha, row.gate_sha))

    def approvals(self, kind: str, name: str, version: str) -> list[ApprovalRow]:
        _check(kind, name, version)
        with self._lock:
            rows = self._db.execute("SELECT approver, channel, decision, at, stepup_at, version_sha, gate_sha FROM approvals "
                                    "WHERE kind=? AND name=? AND version=? ORDER BY id", (kind, name, version)).fetchall()
        return [ApprovalRow(*r) for r in rows]

    def add_transition(self, kind: str, name: str, version: str, from_state: str | None, to_state: str, op: str,
                       actor: str, reason: str | None) -> None:
        _check(kind, name, version)
        with self._lock:
            self._db.execute("INSERT INTO transitions (kind, name, version, from_state, to_state, op, actor, reason, at) "
                             "VALUES (?,?,?,?,?,?,?,?,?)", (kind, name, version, from_state, to_state, op, actor, reason,
                                                            self._now()))

    def transitions(self, kind: str, name: str) -> list[Transition]:
        _check(kind, name)
        with self._lock:
            rows = self._db.execute("SELECT seq, kind, name, version, from_state, to_state, op, actor, reason, at FROM "
                                    "transitions WHERE kind=? AND name=? ORDER BY seq", (kind, name)).fetchall()
        return [Transition(*r) for r in rows]

    def set_test_pointer(self, kind: str, name: str, version: str, sha256: str, *, actor: str) -> None:
        _check(kind, name, version)
        with self._lock:
            self._db.execute("INSERT INTO studio_env (kind, name, env, version, sha256, promoted_by, at) VALUES (?,?,'test',?,?,?,?) ON CONFLICT(kind, name, env) DO UPDATE SET "
                             "version=excluded.version, sha256=excluded.sha256, promoted_by=excluded.promoted_by, "
                             "at=excluded.at", (kind, name, version, sha256, actor, self._now()))

    def test_pointer(self, kind: str, name: str) -> TestPointer | None:
        _check(kind, name)
        with self._lock:
            r = self._db.execute("SELECT version, sha256, promoted_by, at FROM studio_env WHERE kind=? AND name=? AND env='test'",
                                 (kind, name)).fetchone()
        return TestPointer(*r) if r else None

    def set_canary(self, kind: str, name: str, version: str, sha256: str, *, share: int, calls: list[str], actor: str) -> None:
        _check(kind, name, version)
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO studio_env (kind, name, env, version, sha256, promoted_by, at, share, calls) "
                             "VALUES (?,?,'canary',?,?,?,?,?,?)",
                             (kind, name, version, sha256, actor, self._now(), share, json.dumps(calls)))

    def staged(self) -> list[tuple[str, str, str, str, int, list[str]]]:
        """(env, kind, name, version, share, calls) of each pointer at a version still waiting to go live. A version that
        went live, was rejected or was disabled is staged nowhere."""
        with self._lock:
            rows = self._db.execute(
                "SELECT e.env, e.kind, e.name, e.version, e.share, e.calls FROM studio_env e JOIN versions v USING "
                "(kind, name, version) WHERE v.state='candidate' AND v.disabled=0 ORDER BY e.env, e.kind, e.name").fetchall()
        return [(*r[:5], json.loads(r[5])) for r in rows]

    def objects(self) -> list[tuple[str, str]]:
        """Every (kind, name) with a draft or a version, sorted."""
        with self._lock:
            return [tuple(r) for r in self._db.execute(
                "SELECT kind, name FROM drafts UNION SELECT kind, name FROM versions ORDER BY kind, name")]

    def record_impact_seen(self, kind: str, name: str, version: str, user: str) -> None:
        """Set by the impact route when an approver has viewed which flows share this agent."""
        _check(kind, name, version)
        with self._lock:
            self._db.execute("INSERT OR IGNORE INTO impact_seen VALUES (?,?,?,?,?)", (kind, name, version, user, self._now()))

    def impact_seen(self, kind: str, name: str, version: str) -> frozenset[str]:
        _check(kind, name, version)
        with self._lock:
            rows = self._db.execute("SELECT user FROM impact_seen WHERE kind=? AND name=? AND version=?",
                                    (kind, name, version)).fetchall()
        return frozenset(r[0] for r in rows)
