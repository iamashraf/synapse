"""The durable store: the bank tables and the calls table, in one SQLite file or in call-state's Postgres database
(STORE_BACKEND=sqlite|postgres; sqlite stays until the cutover, lock-design D9).

Tokens are stored as SHA-256 hashes only. A pending freeze keeps its card but never its confirmation, so a restart asks
the caller again (fails closed). The call dict's plain tokens, handles and clock readings are not stored: handles are
rebuilt from the customer's cards, the clock restarts."""
import contextlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
import weakref
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg

from synapse import otel
from synapse.callmemory import CallMemory
from synapse.callstate import hitl, observer_routes, pgconn
from synapse.callstate.transcript import MAX_TEXT, mask

log = logging.getLogger("synapse.callstate")
MAX_INBOUND = 500  # chat_inbound rows per call
DB_ERRORS = (sqlite3.Error, psycopg.Error)  # what a route maps to 503 "state unavailable", on either backend
BACKENDS = ("sqlite", "postgres")

# calls.guard_locked: 0 open, 1 locked, 2 locked and escalated (save adds the two flags, load reads them back)
CALLS = """CREATE TABLE IF NOT EXISTS calls(
    id TEXT PRIMARY KEY, room TEXT, state TEXT, customer_id TEXT, keypad_hash TEXT, worker_hash TEXT,
    record TEXT, pending TEXT, pending_handoff TEXT, dispatches INT, agent_seen INT, caller_seen INT, created_at REAL, caller_sid TEXT,
    flow TEXT, transcript TEXT NOT NULL DEFAULT '[]', trace_id TEXT,
    ended_reason TEXT, ended_at REAL,
    client TEXT, caller_joined INT DEFAULT 0, voice_attempts INT DEFAULT 0, trace_span TEXT, channel TEXT NOT NULL DEFAULT 'voice',
    chat_consumed INT NOT NULL DEFAULT 0, connector_calls INT NOT NULL DEFAULT 0, guard_locked INT NOT NULL DEFAULT 0, keypad_misses INT NOT NULL DEFAULT 0,
    summary_off INT NOT NULL DEFAULT 0, tool_calls TEXT NOT NULL DEFAULT '{}', start_fault INT NOT NULL DEFAULT 0)"""
CHAT_INBOUND = """CREATE TABLE IF NOT EXISTS chat_inbound(
    id INTEGER PRIMARY KEY AUTOINCREMENT, call_id TEXT NOT NULL, text TEXT NOT NULL, channel TEXT NOT NULL DEFAULT 'chat',
    ts TEXT NOT NULL)"""
EVENTS = """CREATE TABLE IF NOT EXISTS call_events(
    seq INTEGER PRIMARY KEY AUTOINCREMENT, call_id TEXT NOT NULL, trace_id TEXT, at TEXT NOT NULL, kind TEXT NOT NULL,
    data TEXT NOT NULL)"""
# audit rows (JSONL and chain) a change produced, written in the change's own transaction and drained to the files after
# COMMIT, oldest first (lock-design D5): a crash between the two no longer loses them; it can repeat the last batch once
OUTBOX = """CREATE TABLE IF NOT EXISTS audit_outbox(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, row TEXT NOT NULL)"""
COLUMNS = ("id, room, state, customer_id, keypad_hash, worker_hash, record, pending, pending_handoff, dispatches, "
           "agent_seen, caller_seen, created_at, caller_sid, flow, transcript, trace_id, ended_reason, ended_at, "
           "client, caller_joined, voice_attempts, trace_span, channel, chat_consumed, connector_calls, guard_locked, last_message_at, keypad_misses, summary_off, tool_calls, start_fault")
CHANNELS = ("voice", "chat", "chat+voice")
# Why a call ended -> who ended it: the one closed vocabulary of `ended_reason`, written once per call (app.py finish).
END_REASONS = {
    "hangup": "caller",         # the page's hang-up button
    "caller_left": "caller",    # the caller's connection closed without it (tab closed, network gone and no rejoin)
    "goodbye": "agent",         # end_call: the caller was done, the agent said goodbye
    "lapse": "agent",           # the caller stayed silent
    "turn_limit": "agent",      # a flow step's turn cap
    "no_colleague": "agent",    # the caller needed a person and none could come
    "flow_end": "agent",        # the flow reached an end step
    "agent_fault": "agent",     # the model or a speech service failed: the closing line, or the library gave up
    "observer_end": "supervisor",  # the observer ended a risky call
    "staff_end": "person",      # a person (desk owner or supervisor) ended it; the audit row names them
    "closed": "system",         # the worker's job ended with no reason above (an older worker, a drain)
    "expired": "system",        # call-state's own end: never joined, idle chat, no agent
}
WORKER_END_REASONS = frozenset({"caller_left", "closed"} | {r for r, who in END_REASONS.items() if who == "agent"})
_SET_ALL = ", ".join(f"{c}=?" for c in COLUMNS.split(", ")[1:])
EVENT_KEYS = {"call_id", "trace_id", "at", "kind", "data"}
# an event row may name one data key: older rows of the same call and kind with that value go. Compared as text on both sides:
# SQLite's json_extract keeps the JSON type, the Postgres one (PG_FUNCTIONS) returns text
REPLACES = {k: f"DELETE FROM call_events WHERE call_id=? AND kind=? AND CAST(json_extract(data, '$.{k}') AS TEXT)=CAST(? AS TEXT)"
            for k in ("seq", "who", "name")}
EVENT_CAP = 20000  # newest rows kept, every kind but call.delta
TRIM_EVERY = 100  # the two cap DELETEs run on about every 100th add_events, so a cap holds to within that many writes
DELTA_CAP = 60000  # newest call.delta rows kept: about 3 per graph move, so they get their own cap and never trim other history
# calls columns added after the first release; on Postgres ADD COLUMN IF NOT EXISTS, so the same list builds a new table there
ADDED_CALL_COLUMNS = (("caller_sid", "TEXT"), ("flow", "TEXT"), ("transcript", "TEXT NOT NULL DEFAULT '[]'"), ("trace_id", "TEXT"),
                      ("ended_reason", "TEXT"), ("ended_at", "REAL"), ("client", "TEXT"),
                      ("caller_joined", "INT DEFAULT 0"), ("voice_attempts", "INT DEFAULT 0"), ("trace_span", "TEXT"),
                      ("channel", "TEXT NOT NULL DEFAULT 'voice'"), ("chat_consumed", "INT NOT NULL DEFAULT 0"), ("connector_calls", "INT NOT NULL DEFAULT 0"),
                      ("guard_locked", "INT NOT NULL DEFAULT 0"), ("last_message_at", "REAL"), ("keypad_misses", "INT NOT NULL DEFAULT 0"),
                      ("summary_off", "INT NOT NULL DEFAULT 0"), ("tool_calls", "TEXT NOT NULL DEFAULT '{}'"),  # per built-in tool: ToolSpec.max_calls
                      ("start_fault", "INT NOT NULL DEFAULT 0"),  # the line could not run at start: the worker hands over at once
                      ("ver", "INT NOT NULL DEFAULT 0"))  # transactions that wrote the row: the stale-cache tripwire (claim)
# SQLite's two JSON functions the queries use, for '$.key' paths only. json_extract returns text here (SQLite keeps the JSON type)
PG_FUNCTIONS = (
    "CREATE OR REPLACE FUNCTION json_extract(doc text, path text) RETURNS text LANGUAGE sql IMMUTABLE "
    "AS $$ SELECT (replace(doc, '\\u0000', '\\ufffd')::jsonb) #>> string_to_array(substr(path, 3), '.') $$",  # jsonb refuses \u0000
    "CREATE OR REPLACE FUNCTION json_valid(doc text) RETURNS boolean LANGUAGE sql IMMUTABLE AS $$ SELECT pg_input_is_valid(replace(doc, '\\u0000', '\\ufffd'), 'jsonb') $$")
_open: "weakref.WeakSet[Store]" = weakref.WeakSet()  # every store this process opened: tests close them (close_all)


_holders: dict[tuple, "weakref.ref[Store]"] = {}  # database -> the store in this process that holds K_SINGLETON


def _take_singleton(store: "Store") -> "pgconn.Singleton":
    """A second Store on the same database in this process (a restart in a test) takes over: the first is closed. Another
    process holding the database is refused (pgconn.SecondProcess)."""
    kw = pgconn.settings()
    key = (kw["host"], kw["port"], kw["dbname"], os.environ.get("CALLSTATE_PG_SCHEMA", ""))
    if (old := _holders.get(key)) is not None and (old := old()) is not None and old is not store:
        log.warning("a second store in this process opened the same database: the first one is closed")
        old.close()
    single = pgconn.Singleton()
    _holders[key] = weakref.ref(store)
    return single


def close_all() -> None:
    for s in list(_open):
        s.close()


def cutoff_of(now: datetime, days: int) -> str:
    return (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


VALID_AT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")  # [0-9] not \d: \d also matches other scripts' digits; anything else never compares as old


def valid_at(at) -> bool:
    return isinstance(at, str) and VALID_AT.fullmatch(at) is not None


def blank_chat(lines: list[dict], call_channel: str | None, cutoff: str) -> int:
    """Blank the text of transcript lines older than cutoff whose channel is chat: the line's own, else its call's (a
    chat+voice call stamps its earlier lines "chat" at the switch, so an untagged line there is voice-era and stays)."""
    chat = [l for l in lines if l.get("text") and (l.get("channel") or call_channel) == "chat"]
    old = [l for l in chat if valid_at(l.get("at")) and l["at"] < cutoff]
    for l in old:
        l["text"] = ""
        l.pop("grounding", None)  # the cited sources' titles and the gate score go with the text
        for t in (l.get("timings") or {}).get("tools") or []:  # a public tool's result is text the caller heard
            t.pop("result", None)
            t.pop("public", None)
    return len(old)


def malformed_chat(lines: list[dict], call_channel: str | None) -> int:
    """Chat lines with text whose `at` is missing, null or not a valid timestamp: never purged, so counted (visible, not silent)."""
    return sum(1 for l in lines if l.get("text") and (l.get("channel") or call_channel) == "chat" and not valid_at(l.get("at")))


class _Rows:
    """A statement's rows, read in full while the lock was held; the cursor parts the callers use."""
    def __init__(self, cur: sqlite3.Cursor):
        self._it = iter(cur.fetchall())
        self.lastrowid, self.rowcount, self.description = cur.lastrowid, cur.rowcount, cur.description

    def fetchone(self):
        return next(self._it, None)

    def fetchall(self):
        return list(self._it)

    def __iter__(self):
        return self._it


class LockedConn:
    """The one shared connection, safe across threads. Each statement runs and is read to the end under one RLock (the
    store's `_tx`, which is also the app's lock); a thread that opens a transaction keeps the lock until it ends, so no
    other thread's statement can join it. `in_transaction` is this thread's own transaction only."""
    dialect = "sqlite"
    def __init__(self, conn: sqlite3.Connection, lock):
        self._conn, self._lock, self._owner = conn, lock, None

    def __getattr__(self, name):
        return getattr(self._conn, name)

    @property
    def in_transaction(self) -> bool:
        return self._owner == threading.get_ident()

    def execute(self, sql: str, params=()) -> _Rows:
        with self._lock:
            mine = self._owner == threading.get_ident()
            try:
                return _Rows(self._conn.execute(sql, params))
            finally:
                if self._conn.in_transaction and not mine:  # BEGIN or SAVEPOINT: hold one more count until it ends
                    self._lock.acquire()
                    self._owner = threading.get_ident()
                elif mine and not self._conn.in_transaction:  # COMMIT, ROLLBACK, RELEASE or SQLite's own rollback
                    self._owner = None
                    self._lock.release()


class StaleCall(Exception):
    """The call's row does not hold the version the cache expects: another writer, or a commit whose reply was lost. Nothing ran."""


def quality_checks(conn, call_id: str) -> list[dict]:
    """The newest quality check per transcript line, by seq: verdict, reason and the tool results it was judged against."""
    checks = {}
    for (raw,) in conn.execute("SELECT data FROM call_events WHERE call_id=? AND kind='call.signal' ORDER BY seq", (call_id,)):
        if (d := json.loads(raw)).get("name") == "quality":
            checks[d["turn"]] = {"turn": d["turn"], "value": d["value"], "reason": d.get("reason", ""), "tools": d.get("tools", [])}
    return sorted(checks.values(), key=lambda c: c["turn"])


def signal_history(conn, call_id: str) -> list[dict]:
    """Every observer signal of the call, oldest first, without the quality check's tool results (quality_checks has them)."""
    # shortcut: call_events is trimmed at EVENT_CAP, so a very old call loses its history; give signals their own table then
    rows = conn.execute("SELECT seq, at, data FROM call_events WHERE call_id=? AND kind='call.signal' ORDER BY seq", (call_id,)).fetchall()
    return [{"seq": seq, "at": at, **{k: v for k, v in json.loads(d).items() if k != "tools"}} for seq, at, d in rows]


LOCK_WAIT_BUCKETS = (0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5)


class WaitTimedRLock:
    """The app's one lock, an RLock that counts each wait: an acquire that cannot take it at once records how long it waited
    (synapse.callstate.lock_wait). A free lock is taken on the first try, so it costs one method call and no clock read."""

    def __init__(self):
        self._lock = threading.RLock()

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        if self._lock.acquire(False):
            return True
        if not blocking:
            return False
        started = time.perf_counter()
        got = self._lock.acquire(True, timeout)
        otel.observe(__name__, "synapse.callstate.lock_wait", time.perf_counter() - started, unit="s", buckets=LOCK_WAIT_BUCKETS)
        return got

    __enter__ = acquire

    def release(self) -> None:
        self._lock.release()

    def __exit__(self, *exc) -> None:
        self._lock.release()

    def _is_owned(self) -> bool:
        return self._lock._is_owned()


class Store:
    _adds = 0  # add_events calls so far: the cap trim runs on every TRIM_EVERY-th
    lock_factory = WaitTimedRLock  # the app's one lock; a test swaps in a timed one (tests/test_callstate_holds.py)

    def __init__(self, path: str, backend: str | None = None):
        """`path` is the SQLite file; on Postgres (backend or STORE_BACKEND) the CALLSTATE_PG_* keys name the database instead."""
        self.backend = backend or os.environ.get("STORE_BACKEND", "sqlite")
        if self.backend not in BACKENDS:
            raise ValueError("STORE_BACKEND must be one of " + ", ".join(BACKENDS))
        self.secrets_of = lambda call_id: ()  # create_app swaps in the call's live tokens (only the hashes are stored)
        self._tx = self.lock_factory()  # the one lock over the one connection; create_app uses it as the app's lock
        self._waiters: dict[str, set] = {}  # call id -> {(loop, asyncio.Event)} of long-polls waiting for a message
        self._wlock = threading.Lock()
        self._ev_waiters: dict[str | None, set] = {}  # call id (None: any call) -> {(loop, asyncio.Event)} waiting for an event row
        _open.add(self)
        self._singleton = None
        if self.backend == "postgres":
            self.conn = pgconn.PgConn(pgconn.connect, self._tx, strict=os.environ.get("CALLSTATE_STRICT_TX") == "1")
            self._singleton = _take_singleton(self)  # before any DDL: a second process stops here (SecondProcess)
            self.conn.held = self._singleton.alive
            with self.migrating() as admin:  # K_MIGRATE orders whole startups
                with self.tx():  # K_WRITE makes this one atomic
                    for ddl in (*PG_FUNCTIONS, CALLS, *(f"ALTER TABLE calls ADD COLUMN {c} {d}" for c, d in ADDED_CALL_COLUMNS)):
                        self.conn.execute(ddl)
                    self._tables()
                if os.environ.get("FLOW_EXEC") == "graph":  # the graph engine's checkpoint tables, at startup only
                    from synapse.callstate import graphexec
                    graphexec.setup(admin)
            return
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(p, os.O_RDWR | os.O_CREAT, 0o600))  # owner only; SQLite gives its journal the same mode
        os.chmod(p, 0o600)
        self.conn = LockedConn(sqlite3.connect(p, isolation_level=None, check_same_thread=False), self._tx)
        # secure_delete from the open: a forget's summary blank and the escalation directive purge share this connection
        for pragma in ("journal_mode=DELETE", "synchronous=FULL", "busy_timeout=5000", "secure_delete=ON"):
            self.conn.execute(f"PRAGMA {pragma}")
        self.conn.execute(CALLS)
        self.conn.execute("BEGIN IMMEDIATE")  # the column check and the ALTERs under one write lock: a second starter waits and then sees them
        have = {r[1] for r in self.conn.execute("PRAGMA table_info(calls)")}
        for col, ddl in ADDED_CALL_COLUMNS:
            if col not in have:  # a file from before this column
                self.conn.execute(f"ALTER TABLE calls ADD COLUMN {col} {ddl}")
        self.conn.execute("COMMIT")
        self._tables()

    def _tables(self) -> None:
        self.conn.execute(EVENTS)
        self.conn.execute(OUTBOX)
        self.conn.execute(CHAT_INBOUND)
        self.conn.execute("CREATE INDEX IF NOT EXISTS chat_inbound_call ON chat_inbound(call_id, id)")
        self.conn.execute("CREATE INDEX IF NOT EXISTS call_events_call ON call_events(call_id, kind)")  # replaces and live rows read by call
        # the two trims of add_events each find their cap's boundary row without walking the other kind's rows
        self.conn.execute("CREATE INDEX IF NOT EXISTS call_events_delta ON call_events(seq) WHERE kind = 'call.delta'")
        self.conn.execute("CREATE INDEX IF NOT EXISTS call_events_rest ON call_events(seq) WHERE kind != 'call.delta'")
        self.conn.execute("CREATE INDEX IF NOT EXISTS chat_inbound_ts ON chat_inbound(ts)")  # the retention purge reads by age
        # an existing customer id a call typed and missed (or met locked): the separation of duties binds the call's person to it.
        # An unknown id is never stored; nothing but that guard reads it. It goes with its call, the customer's forget and retention
        self.conn.execute("CREATE TABLE IF NOT EXISTS call_tries(call_id TEXT, customer_id TEXT, PRIMARY KEY(call_id, customer_id))")
        observer_routes.init(self.conn)
        self.conn.execute(hitl.REVIEWS)  # the retention sweep reads it (hitl.init adds its indexes in create_app)

    def close(self) -> None:
        _open.discard(self)
        self.conn.close()
        if self._singleton is not None:
            self._singleton.close()

    def migrating(self):
        """Startup DDL and seed: K_MIGRATE on Postgres (one startup at a time across processes). SQLite: each step's BEGIN IMMEDIATE."""
        return pgconn.migrating() if self.backend == "postgres" else contextlib.nullcontext()

    def ready(self) -> bool:
        """Readiness: on Postgres the singleton connection is up and still holds K_SINGLETON (it reconnects and re-takes it)."""
        return self._singleton.alive() if self._singleton is not None else True

    @property
    def lock(self):
        """The one lock over the one connection (create_app uses it as the app's lock)."""
        return self._tx

    @contextmanager
    def tx(self):
        """BEGIN IMMEDIATE ... COMMIT, or ROLLBACK on any exception (which then propagates)."""
        with self._tx:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                if self.conn.in_transaction:  # the database may have ended it already (SQLite's own rollback, a lost connection)
                    self.conn.execute("ROLLBACK")
                raise
            self.conn.execute("COMMIT")

    def save_call(self, call: dict, ver: int | None = None) -> None:
        """The whole row. With `ver`: only over the version this transaction claimed (StaleCall otherwise), as every change does.
        Without: written whole, inserted at version 0 or replacing the row's columns (a new call; a test or tool writing a row)."""
        vals = self._values(call)
        if ver is None:
            self.conn.execute(f"INSERT INTO calls({COLUMNS}) VALUES({','.join('?' * len(vals))}) "
                              f"ON CONFLICT(id) DO UPDATE SET {', '.join(f'{c}=excluded.{c}' for c in COLUMNS.split(', ')[1:])}", vals)
            return
        if self.conn.execute(f"UPDATE calls SET {_SET_ALL} WHERE id=? AND ver=?", (*vals[1:], vals[0], ver)).rowcount != 1:
            raise StaleCall(call["id"])

    def claim(self, call_id: str, ver: int) -> int:
        """The first statement of a call's change: locks its row, counts this transaction on it and checks the cache's version.
        The new version, or StaleCall (another writer, or a lost commit reply) before any handler code runs."""
        row = self.conn.execute("UPDATE calls SET ver=ver+1 WHERE id=? RETURNING ver", (call_id,)).fetchone()
        if row is None or row[0] != ver + 1:
            raise StaleCall(call_id)
        return row[0]

    def vers(self) -> dict[str, int]:
        """The version of every live call: the cache's side of the claim check (load_calls' rows)."""
        return dict(self.conn.execute("SELECT id, ver FROM calls WHERE state != 'ended'").fetchall())

    def ver_of(self, call_id: str) -> int | None:
        row = self.conn.execute("SELECT ver FROM calls WHERE id=?", (call_id,)).fetchone()
        return None if row is None else row[0]

    def _values(self, call: dict) -> tuple:
        pending = call.get("pending")
        if pending:
            pending = {**pending, "confirmed_at": None}  # card_id and action; ruling 2: a confirmation is not durable
        ended = call["state"] == "ended"
        reason = call.get("ended_reason")
        if reason is not None and reason not in END_REASONS:
            raise ValueError("ended_reason must be one of " + ", ".join(END_REASONS))
        return (call["id"], call["room"], call["state"], call["customer_id"], call["keypad_hash"], call["worker_hash"],
             call["record"].model_dump_json(), None if ended or not pending else json.dumps(pending),
             None if ended else call["pending_handoff"], call["dispatches"], int(call["agent_seen"]),
             int(call["caller_seen"]), call["created_at"], call.get("caller_sid"), json.dumps(call.get("flow")),
             json.dumps(call.get("transcript") or []), call.get("trace_id"), reason, call.get("ended_at"),
             call.get("client"), int(call.get("caller_joined", False)), call.get("voice_attempts", 0), call.get("trace_span"),
             call.get("channel", "voice"), call.get("chat_consumed", 0), call.get("connector_calls", 0), int(bool(call.get("guard_locked"))) + int(bool(call.get("guard_escalated"))), call.get("last_message_at"), call.get("keypad_misses", 0),
             int(bool(call.get("summary_off"))), json.dumps(call.get("tool_calls") or {}), int(bool(call.get("start_fault"))))

    def add_events(self, rows: list[dict]) -> list[int]:
        """Append events and, on about every TRIM_EVERY-th call, trim to the newest EVENT_CAP; the new rows' seqs. Joins an open tx, else runs in its own."""
        for r in rows:
            if set(r) - {"replaces"} != EVENT_KEYS or r.get("replaces", "seq") not in REPLACES:
                raise ValueError("event keys must be exactly " + ", ".join(sorted(EVENT_KEYS)))
        seqs: list[int] = []

        def write():
            for r in rows:  # delete-then-insert in one transaction: the replacement gets a larger seq, so a cursor on the old row skips nothing
                if key := r.get("replaces"):
                    self.conn.execute(REPLACES[key], (r["call_id"], r["kind"], r["data"][key]))
                seqs.append(self.conn.execute("INSERT INTO call_events(call_id, trace_id, at, kind, data) VALUES(?,?,?,?,?) RETURNING seq",
                                              (r["call_id"], r["trace_id"], r["at"], r["kind"], json.dumps(r["data"]))).fetchone()[0])
            self._adds += 1
            if self._adds % TRIM_EVERY == 0:
                self.conn.execute("DELETE FROM call_events WHERE kind != 'call.delta' AND seq <= (SELECT seq FROM call_events "
                                  "WHERE kind != 'call.delta' ORDER BY seq DESC LIMIT 1 OFFSET ?)", (EVENT_CAP,))
                self.conn.execute("DELETE FROM call_events WHERE kind = 'call.delta' AND seq <= (SELECT seq FROM call_events "
                                  "WHERE kind = 'call.delta' ORDER BY seq DESC LIMIT 1 OFFSET ?)", (DELTA_CAP,))
            self.wake_events({r["call_id"] for r in rows})
        if self.conn.in_transaction:
            write()
        else:
            with self.tx():
                write()
        return seqs

    def outbox_put(self, rows: list[tuple[str, str]]) -> None:
        """(kind, row JSON) pairs, inside the caller's open transaction: they commit or roll back with the change."""
        for kind, row in rows:
            self.conn.execute("INSERT INTO audit_outbox(kind, row) VALUES(?,?)", (kind, row))

    def outbox_rows(self) -> list[tuple[int, str, str]]:
        return self.conn.execute("SELECT id, kind, row FROM audit_outbox ORDER BY id").fetchall()

    def outbox_done(self, last_id: int) -> None:
        with self.tx():
            self.conn.execute("DELETE FROM audit_outbox WHERE id <= ?", (last_id,))

    def drop_partials(self, call_id: str, who: str | None = None, seg: str | None = None) -> None:
        """Delete a call's live partial rows: all, one speaker's, or one speaker's segment. Joins an open tx."""
        sql, args = "DELETE FROM call_events WHERE call_id=? AND kind='call.transcript_partial'", [call_id]
        if who is not None:
            sql, args = sql + " AND CAST(json_extract(data, '$.who') AS TEXT)=CAST(? AS TEXT)", args + [who]
        if seg is not None:
            sql, args = sql + " AND CAST(json_extract(data, '$.seg') AS TEXT)=CAST(? AS TEXT)", args + [seg]
        self.conn.execute(sql, args)

    def live_rows(self, call_id: str) -> list[dict]:
        """A call's current partial and speaking rows (at most one per kind and speaker: they replace by who), oldest first."""
        return [{"at": a, "kind": k, "data": json.loads(d)} for a, k, d in self.conn.execute(
            "SELECT at, kind, data FROM call_events WHERE call_id=? AND kind IN ('call.transcript_partial', 'call.speaking') ORDER BY seq",
            (call_id,))]

    def quality_of(self, call_id: str) -> dict[int, str]:
        """Transcript line seq to the quality observer's newest verdict on it, for the agent measures."""
        rows = self.conn.execute("SELECT data FROM call_events WHERE call_id=? AND kind='call.signal' ORDER BY seq", (call_id,))
        return {d["turn"]: d["value"] for d in (json.loads(r[0]) for r in rows.fetchall()) if d.get("name") == "quality"}

    def events_after(self, seq: int, limit: int = 200) -> tuple[list[dict], int, bool]:
        limit = max(1, min(limit, 1000))
        # the graph engine's per-node rows are read through Explain (graphexec.timeline), never by the staff feed's readers
        rows = self.conn.execute("SELECT seq, call_id, trace_id, at, kind, data FROM call_events WHERE seq > ? AND kind != 'call.delta' "
                                 "ORDER BY seq LIMIT ?", (seq, limit)).fetchall()
        oldest = self.conn.execute("SELECT MIN(seq) FROM call_events WHERE kind != 'call.delta'").fetchone()[0]  # deltas have their own cap
        gap = seq > 0 and oldest is not None and seq < oldest - 1
        items = [{"seq": a, "call_id": b, "trace_id": c, "at": d, "kind": e, "data": json.loads(f)}
                 for a, b, c, d, e, f in rows]
        return items, items[-1]["seq"] if items else seq, gap

    def signal_at(self, call_id: str, turn: int, name: str) -> tuple[int, str] | None:
        """(seq, value) of the call's newest signal for this turn and name: a retried post finds its own row."""
        return self.conn.execute(
            "SELECT seq, json_extract(data, '$.value') FROM call_events WHERE call_id=? AND kind='call.signal' "
            "AND CAST(json_extract(data, '$.turn') AS TEXT)=CAST(? AS TEXT) AND json_extract(data, '$.name')=? "
            "ORDER BY seq DESC LIMIT 1", (call_id, turn, name)).fetchone()

    def latest_signals(self) -> list[tuple[str, str, str, str]]:
        """(call_id, name, value, at) of the observer's newest signal per call and name; the older rows are the call's history."""
        return self.conn.execute(
            "SELECT call_id, name, value, at FROM (SELECT call_id, json_extract(data, '$.name') AS name, "
            "json_extract(data, '$.value') AS value, at, ROW_NUMBER() OVER (PARTITION BY call_id, json_extract(data, '$.name') "
            "ORDER BY seq DESC) AS n FROM call_events WHERE kind='call.signal') WHERE n=1").fetchall()

    def latest_interventions(self) -> list[tuple[str, str, str, str]]:
        """(call_id, name, value, at) of every intervention event (coach, flag), oldest first: the reader keeps the last per call and name."""
        return self.conn.execute("SELECT call_id, json_extract(data, '$.name'), json_extract(data, '$.value'), at FROM call_events "
                                 "WHERE kind='call.intervention' ORDER BY seq").fetchall()

    def last_seq(self) -> int:
        return self.conn.execute("SELECT COALESCE(MAX(seq), 0) FROM call_events").fetchone()[0]

    def add_inbound_chat(self, call_id: str, text: str) -> dict:
        """Store one chat message from the caller, masked like a transcript line (only the masked text is kept), and wake
        the call's long-polls. ValueError for an unknown or ended call, or past MAX_INBOUND rows. The call's tokens are masked
        only while they are in memory (secrets_of), so after a restart only the house masker applies, as with add_line."""
        row = self.conn.execute("SELECT state FROM calls WHERE id=?", (call_id,)).fetchone()
        if row is None:
            raise ValueError("unknown call")
        if row[0] == "ended":
            raise ValueError("call ended")
        text = mask(text, self.secrets_of(call_id), call_id=call_id)[:MAX_TEXT]  # the call's own keypad and worker tokens too, as add_line does
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        def write():  # the cap is counted inside the insert's transaction so two writers cannot both pass it
            if self.conn.execute("SELECT COUNT(*) FROM chat_inbound WHERE call_id=?", (call_id,)).fetchone()[0] >= MAX_INBOUND:
                raise ValueError("too many messages")
            return self.conn.execute("INSERT INTO chat_inbound(call_id, text, channel, ts) VALUES(?,?,'chat',?) RETURNING id",
                                     (call_id, text, ts)).fetchone()[0]
        if self.conn.in_transaction:
            rid = write()
        else:
            with self.tx():
                rid = write()
        self.wake_inbound(call_id)
        return {"id": rid, "ts": ts}

    def wake_inbound(self, call_id: str) -> None:
        """Wake the call's parked long-polls: a new row, or the call's end (they then answer 409)."""
        with self._wlock:
            for loop, ev in self._waiters.get(call_id, ()):
                loop.call_soon_threadsafe(ev.set)

    def inbound_after(self, call_id: str, after: int, limit: int = 100) -> list[dict]:
        return [{"id": i, "text": t, "ts": ts, "channel": ch} for i, t, ts, ch in self.conn.execute(
            "SELECT id, text, ts, channel FROM chat_inbound WHERE call_id=? AND id>? ORDER BY id LIMIT ?", (call_id, after, limit))]

    def last_inbound(self, call_id: str) -> int:
        return self.conn.execute("SELECT COALESCE(MAX(id), 0) FROM chat_inbound WHERE call_id=?", (call_id,)).fetchone()[0]

    def wake_events(self, call_ids) -> None:
        """Wake the waits parked on these calls' event rows and on any row. They re-read under the store lock, so they see
        the rows only once the writer's transaction is done; a rolled-back write wakes them for nothing, which is harmless."""
        with self._wlock:
            for key in (*call_ids, None):
                for loop, ev in self._ev_waiters.get(key, ()):
                    loop.call_soon_threadsafe(ev.set)

    def watch_events(self, key: str | None, waiter: tuple) -> None:
        with self._wlock:
            self._ev_waiters.setdefault(key, set()).add(waiter)

    def unwatch_events(self, key: str | None, waiter: tuple) -> None:
        with self._wlock:
            if (w := self._ev_waiters.get(key)) is not None:
                w.discard(waiter)
                if not w:
                    del self._ev_waiters[key]

    def watch_inbound(self, call_id: str, waiter: tuple) -> None:
        with self._wlock:
            self._waiters.setdefault(call_id, set()).add(waiter)

    def unwatch_inbound(self, call_id: str, waiter: tuple) -> None:
        with self._wlock:
            if (w := self._waiters.get(call_id)) is not None:
                w.discard(waiter)
                if not w:
                    del self._waiters[call_id]

    def drop_checkpoints(self, call_ids) -> None:
        """Erasure of the graph engine's checkpoints of these calls, every hop thread included. Joins an open tx."""
        from synapse.callstate import graphexec
        if self.backend != "postgres":
            return
        def run():
            for cid in call_ids:
                graphexec.delete_threads(self.conn, cid)
        if self.conn.in_transaction:
            run()
        else:
            with self.tx():
                run()

    def ended_ids(self, call_ids, before: float) -> list[str]:
        """The calls of `call_ids` that ended before `before` (epoch seconds): past retention."""
        out = []
        for cid in call_ids:
            r = self.conn.execute("SELECT state, ended_at FROM calls WHERE id=?", (cid,)).fetchone()
            if r and r[0] == "ended" and r[1] is not None and float(r[1]) < before:
                out.append(cid)
        return out

    def delete_call(self, call_id: str) -> None:
        self.drop_checkpoints([call_id])
        self.conn.execute("DELETE FROM call_events WHERE call_id=?", (call_id,))
        self.conn.execute("DELETE FROM chat_inbound WHERE call_id=?", (call_id,))
        self.conn.execute("DELETE FROM call_tries WHERE call_id=?", (call_id,))
        observer_routes.delete_call(self.conn, call_id)
        self.conn.execute("DELETE FROM calls WHERE id=?", (call_id,))

    def call_ids(self) -> list[str]:
        return [r[0] for r in self.conn.execute("SELECT id FROM calls")]

    def purge_old_inbound(self, now: datetime, days: int = 30) -> int:
        """Delete every chat_inbound row older than the cutoff, orphans included (the batched purge cannot reach a row
        whose call row is gone). SSE replay buffers: none exist for this text, so none are purged."""
        self._secure_delete()
        with self.tx():
            return self.conn.execute("DELETE FROM chat_inbound WHERE ts < ?", (cutoff_of(now, days),)).rowcount

    def purge_old_tries(self, now: datetime, days: int = 30) -> int:
        """Retention for call_tries, which has no time of its own: a try goes once its call started before the cutoff, or its call is gone."""
        self._secure_delete()
        with self.tx():
            return self.conn.execute("DELETE FROM call_tries WHERE call_id NOT IN (SELECT id FROM calls WHERE created_at >= ?)",
                                     ((now - timedelta(days=days)).timestamp(),)).rowcount

    def purge_old_review_payloads(self, now: datetime, days: int = 30) -> int:
        """Retention for a staff review's payload (the read-back and the caller's own words): erased once the review was opened
        before the cutoff; the decision stays."""
        self._secure_delete()
        with self.tx():
            return hitl.drop_payloads(self.conn, "opened_at < ?", ((now - timedelta(days=days)).timestamp(),))

    def purge_chat_text(self, now: datetime, days: int = 30, call_ids: list[str] | None = None) -> dict:
        """Retention: text older than `days` goes from chat_inbound (row deleted), calls.transcript lines and the data of
        call.transcript / call.transcript_update events (text blanked; at, who, seq and the call rows stay). Every
        timestamp here is %Y-%m-%dT%H:%M:%SZ in UTC, so the cutoff compares as a string. Returns what changed; a rerun changes 0.
        `call_ids` limits the purge to those calls (a batch); None is every call.
        SSE replay buffers: none exist for this text, so none are purged.
        Not purged: the CallMemory copy of a transcript kept by the worker (workers/common.py).
        Known limits: a call that switched to chat+voice before the switch stamped its lines keeps them (untagged, so
        they read as voice-era); chat typed after the switch is purged only once the worker sends each turn's channel."""
        cutoff = cutoff_of(now, days)
        marks = ",".join("?" * len(call_ids or ()))  # placeholders only: ids are always bound
        args = tuple(call_ids or ())
        own, ev, inbound = ("", "", "") if call_ids is None else (f" WHERE id IN ({marks})", f" AND e.call_id IN ({marks})", f" AND call_id IN ({marks})")
        n = {"chat_inbound": 0, "transcript_lines": 0, "events": 0, "malformed": 0}  # malformed: chat text whose `at` is not a timestamp, kept
        # secure_delete zeroes freed pages in the main db file only. journal_mode=DELETE leaves the old page images (plaintext)
        # in the -journal file until it is unlinked, and unlinking does not erase them. Copies (backups, disk) may remain.
        # Postgres has no equal: old row versions stay until VACUUM and WAL recycling (erasure-contract-note.md).
        self._secure_delete()
        with self._long_tx(), self.tx():
            if self.backend == "postgres":
                self.conn.execute("SET LOCAL statement_timeout = '60s'")  # a batch rewrites up to 50 transcripts
            n["chat_inbound"] = self.conn.execute("DELETE FROM chat_inbound WHERE ts < ?" + inbound, (cutoff, *args)).rowcount
            for cid, chan, raw in self.conn.execute("SELECT id, channel, transcript FROM calls" + own, args).fetchall():
                lines = json.loads(raw)
                if done := blank_chat(lines, chan, cutoff):
                    self.conn.execute("UPDATE calls SET transcript=? WHERE id=?", (json.dumps(lines), cid))
                    n["transcript_lines"] += done
                n["malformed"] += malformed_chat(lines, chan)
            for seq, at, raw, chan in self.conn.execute(
                    "SELECT e.seq, e.at, e.data, c.channel FROM call_events e LEFT JOIN calls c ON c.id = e.call_id "
                    "WHERE e.at < ? AND e.kind IN ('call.transcript', 'call.transcript_update')" + ev, (cutoff, *args)).fetchall():
                if not valid_at(at):  # only a well-formed time compares as old
                    continue
                data = json.loads(raw)
                if data.get("text") and (data.get("channel") or chan) == "chat":
                    data["text"] = ""
                    data.pop("tools", None)  # tool results and cited sources go with the text, as in the stored line
                    data.pop("sources", None)
                    self.conn.execute("UPDATE call_events SET data=? WHERE seq=?", (json.dumps(data), seq))
                    n["events"] += 1
            for at, raw, chan in self.conn.execute(
                    "SELECT e.at, e.data, c.channel FROM call_events e LEFT JOIN calls c ON c.id = e.call_id "
                    "WHERE e.at IS NOT NULL AND e.kind IN ('call.transcript', 'call.transcript_update')" + ev, args).fetchall():
                data = json.loads(raw)
                if not valid_at(at) and data.get("text") and (data.get("channel") or chan) == "chat":
                    n["malformed"] += 1
        return n

    @contextmanager
    def _long_tx(self):
        """The purge's 60 s transaction cap (lock-design 2.3). SET LOCAL does not move a running transaction's timer (measured on 18.4),
        so the session value is raised before BEGIN and reset after, under the lock: no other transaction starts in between."""
        if self.backend != "postgres":
            yield
            return
        with self._tx:
            self.conn.execute("SET transaction_timeout = '60s'")
            try:
                yield
            finally:
                try:
                    self.conn.execute("RESET transaction_timeout")
                except DB_ERRORS:  # the connection is gone: a new one starts with the 30 s default anyway
                    pass

    def _secure_delete(self) -> None:
        if self.backend == "sqlite":
            self.conn.execute("PRAGMA secure_delete=ON")

    def _calls(self, tail: str, args: tuple = ()) -> list[dict]:
        """Rows to call dicts; tail is a fixed SQL fragment from this module, never caller text."""
        out = []
        for (cid, room, state, cust, kh, wh, rec, pend, ph, disp, a, c, created, sid, flow, transcript, trace_id,
             ended_reason, ended_at, client, joined, va, trace_span, channel, consumed, cc, gl, lma, km, so, tc, sf) in self.conn.execute(f"SELECT {COLUMNS} FROM calls {tail}", args).fetchall():
            handles = {}
            if cust and state != "ended":  # same order as verify builds them; an ended call acts on nothing, so no card query per row
                ids = [r[0] for r in self.conn.execute("SELECT card_id FROM cards WHERE customer_id=? ORDER BY card_id", (cust,))]
                handles = {f"card-{i}": card_id for i, card_id in enumerate(ids, 1)}
            out.append({"id": cid, "room": room, "state": state, "customer_id": cust, "keypad_hash": kh,
                        "worker_hash": wh, "record": CallMemory.model_validate_json(rec),
                        "pending": json.loads(pend) if pend else None, "pending_handoff": ph, "pending_at": 0.0,
                        "handles": handles, "dispatches": disp, "agent_seen": bool(a), "caller_seen": bool(c),
                        "created_at": created, "caller_sid": sid, "flow": json.loads(flow) if flow else None,
                        "transcript": json.loads(transcript), "trace_id": trace_id,
                        "ended_reason": ended_reason, "ended_at": ended_at, "client": client or "unknown",
                        "caller_joined": bool(joined), "voice_attempts": va or 0, "trace_span": trace_span,
                        "channel": channel or "voice", "chat_consumed": consumed or 0, "connector_calls": cc or 0, "guard_locked": bool(gl), "guard_escalated": (gl or 0) >= 2, "last_message_at": lma, "keypad_misses": km or 0,
                        "summary_off": bool(so), "tool_calls": json.loads(tc) if tc else {}, "start_fault": bool(sf)})
        return out

    def load_calls(self) -> dict[str, dict]:
        return {c["id"]: c for c in self._calls("WHERE state != 'ended' ORDER BY created_at")}

    def load_ended(self, limit: int = 200) -> list[dict]:
        return self._calls("WHERE state = 'ended' ORDER BY ended_at DESC, created_at DESC LIMIT ?",
                           (max(1, min(limit, 1000)),))

    def trace_of(self, call_id: str) -> tuple[str | None, str | None] | None:
        """(trace_id, trace_span) of one call, ended or not: one primary-key probe, no row decoded."""
        return self.conn.execute("SELECT trace_id, trace_span FROM calls WHERE id=?", (call_id,)).fetchone()

    def set_trace_span(self, call_id: str, span: str | None, keep: str | None) -> bool:
        """An old row's root span id, only over the value it had then (`keep`). True when the row took it."""
        return self.conn.execute("UPDATE calls SET trace_span=? WHERE id=? AND COALESCE(trace_span, '')=?", (span, call_id, keep or "")).rowcount == 1

    def get_ended(self, call_id: str) -> dict | None:
        return next(iter(self._calls("WHERE state = 'ended' AND id = ?", (call_id,))), None)
