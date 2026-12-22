"""Call-state's Postgres connection settings (STORE_BACKEND=postgres): where the server is, and the limits every session runs with.

The keys are the ones deploy/compose.callstate-pg.yaml and compose.mtls.yaml set. There is no DSN string: the password is read from
its file, never from the environment. Every session gets the timeouts as startup options, so no transaction can forget them."""
import contextlib
import functools
import logging
import os
import re
import socket
import threading
import time
import zlib
from pathlib import Path

import psycopg
from psycopg import pq
from psycopg.adapt import Dumper
from psycopg.types.string import StrDumperUnknown

from synapse import otel

# The two-integer advisory key space. 1398361665 is ASCII "SYNA"; call-state has its own database, so nothing else shares it.
log = logging.getLogger("synapse.callstate")
KEY_CLASS = 1398361665
K_WRITE = 1  # transaction scope: every write transaction takes it first (the port of SQLite's BEGIN IMMEDIATE)
K_SINGLETON = 2  # session scope: the one call-state process
K_MIGRATE = 3  # session scope: startup DDL and seed
# connections one call-state process opens: W (every statement, under the app lock: lock-design rule 4), the singleton's, and the
# startup migration's. No pool: P1 serialises every statement, so a second store connection would only wait (rung 0)
CONNECTIONS = 3

# Server-side limits (lock-design 2.3). lock_timeout and idle_in_transaction_session_timeout equal callstate-postgres.conf's.
SESSION_LIMITS = {
    "lock_timeout": "5s",  # the K_WRITE wait behind an outside tool, as SQLite's busy_timeout=5000 was
    "statement_timeout": "10s",  # no route statement is slow; the purge raises it with SET LOCAL
    "idle_in_transaction_session_timeout": "15s",  # longest legal pause in a transaction: the 5 s voiceprint flock plus scrypt
    "transaction_timeout": "30s",  # the hard cap (Postgres 17 and later)
    "synchronous_commit": "on",
}
# Client-side limits: a server that stops answering must not hang the thread that holds the app lock.
SOCKET_LIMITS = {"connect_timeout": 3, "keepalives": 1, "keepalives_idle": 5, "keepalives_interval": 2, "keepalives_count": 3,
                 "tcp_user_timeout": 10000}
_TLS_KEYS = {"sslmode": "CALLSTATE_PG_SSLMODE", "sslrootcert": "CALLSTATE_PG_SSLROOTCERT", "sslcert": "CALLSTATE_PG_SSLCERT",
             "sslkey": "CALLSTATE_PG_SSLKEY"}


def settings(env=os.environ, limits: dict | None = None) -> dict:
    """psycopg.connect keyword arguments from the CALLSTATE_PG_* keys. KeyError names a missing key; the password file must exist."""
    kw = {"host": env["CALLSTATE_PG_HOST"], "port": int(env.get("CALLSTATE_PG_PORT", "5432")), "dbname": env["CALLSTATE_PG_DBNAME"],
          "user": env["CALLSTATE_PG_USER"], "password": Path(env["CALLSTATE_PG_PASSWORD_FILE"]).read_text().strip(),
          "application_name": "synapse-callstate", **SOCKET_LIMITS}
    kw.update({k: env[v] for k, v in _TLS_KEYS.items() if env.get(v)})
    opts = {**SESSION_LIMITS, **(limits or {})}
    kw["options"] = " ".join(f"-c {k}={v}" for k, v in opts.items())
    return kw


# The client's own bound on one statement. The server's timeouts (above) cannot fire when the server is frozen, and TCP timeouts
# cannot either when something between still answers (a port-forward proxy; a paused container's kernel ACKs for it). Past this,
# the socket is cut: the waiting thread gets EOF, the statement fails as a lost connection, and the app lock is released
DEADLINE_S = 15.0  # statement_timeout 10 s plus a margin, so the server's answer comes first whenever it can answer


def _sever(conn) -> None:
    """Shut the connection's socket down from another thread. Not close(): libpq is in use on the waiting thread."""
    try:
        s = socket.socket(fileno=os.dup(conn.pgconn.socket))
        try:
            s.shutdown(socket.SHUT_RDWR)
        finally:
            s.close()
        log.error("a statement passed its %ss client deadline: its connection was cut", DEADLINE_S)
    except (OSError, psycopg.Error):  # already closed: nothing left to cut
        pass


class _Watchdog:
    """One thread for every guarded statement of the process."""
    def __init__(self):
        self._mu, self._due, self._thread = threading.Lock(), {}, None

    @contextlib.contextmanager
    def guard(self, conn, seconds: float):
        key = object()
        with self._mu:
            self._due[key] = (conn, time.monotonic() + seconds)
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="pg-deadline", daemon=True)
                self._thread.start()
        try:
            yield
        finally:
            with self._mu:
                self._due.pop(key, None)

    def _run(self) -> None:
        while True:
            time.sleep(0.25)
            now = time.monotonic()
            with self._mu:  # cut under the lock: a guard that ends meanwhile waits, so no later statement starts before the cut
                late = [k for k, (_, due) in self._due.items() if due <= now]
                for k in late:
                    _sever(self._due.pop(k)[0])


watchdog = _Watchdog()


class _BoolAsInt(Dumper):
    """SQLite stores a Python bool as 0 or 1, and every flag column here is an integer: keep that, not a Postgres boolean."""
    oid = psycopg.adapters.types["int8"].oid

    def dump(self, obj):
        return b"1" if obj else b"0"


class _NulSafeStr(StrDumperUnknown):
    """Postgres text cannot hold NUL, which SQLite stored: caller text with one must not fail the write (a 503), so NUL is stored
    as U+FFFD. The one place the two backends store different text."""
    def dump(self, obj):
        return super().dump(obj.replace("\x00", "\ufffd") if "\x00" in obj else obj)


def connect(env=os.environ, limits: dict | None = None):
    """A new autocommit connection: with autocommit off a bare read opens a transaction and the next BEGIN becomes a savepoint."""
    conn = psycopg.connect(autocommit=True, **settings(env, {**search_path(env), **(limits or {})}))
    conn.adapters.register_dumper(bool, _BoolAsInt)
    conn.adapters.register_dumper(str, _NulSafeStr)
    return conn


def search_path(env=os.environ) -> dict:
    """CALLSTATE_PG_SCHEMA, when set, as a session limit: tests and a staging copy use their own schema in one database."""
    schema = env.get("CALLSTATE_PG_SCHEMA")
    if not schema:
        return {}
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", schema):
        raise ValueError("CALLSTATE_PG_SCHEMA must be a lower-case SQL identifier")
    return {"search_path": schema}


def lock_key(kind: int) -> tuple[int, int]:
    """The two-integer advisory key of K_WRITE or K_MIGRATE. A schema (CALLSTATE_PG_SCHEMA) is its own call-state, as for K_SINGLETON:
    its class integer is derived from the schema name, so call-states on different schemas never wait for one another."""
    schema = search_path().get("search_path")
    return (zlib.crc32(b"callstate:" + schema.encode()) & 0x7FFFFFFF if schema else KEY_CLASS, kind)


class CommitUnknown(psycopg.OperationalError):
    """The connection failed after COMMIT was sent: the transaction may or may not have landed. Only a read can tell."""


def _ddl(sql: str) -> str:
    """SQLite column types in CREATE TABLE and ADD COLUMN, as Postgres spells them.
    shortcut: a word-level rewrite of this repo's own DDL (no column is named int, real or blob); goes when SQLite does (D9)."""
    sql = re.sub(r"\bINTEGER PRIMARY KEY AUTOINCREMENT\b", "BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY", sql)
    sql = re.sub(r"\b(INTEGER|INT)\b", "BIGINT", sql)
    sql = re.sub(r"\bREAL\b", "DOUBLE PRECISION", sql)
    sql = re.sub(r"\bBLOB\b", "BYTEA", sql)
    return re.sub(r"\bADD COLUMN (?!IF NOT EXISTS)", "ADD COLUMN IF NOT EXISTS ", sql)


@functools.lru_cache(maxsize=4096)
def translate(sql: str) -> str:
    """SQLite's `?` placeholders as psycopg's `%s`, and every literal `%` doubled (psycopg reads `%` in the whole query string)."""
    if re.match(r"\s*(CREATE\s+TABLE|ALTER\s+TABLE)\b", sql, re.I):
        sql = _ddl(sql)
    # shortcut: only single and double quotes are tracked; a ? or % in a SQL comment or a dollar-quoted string is misread, so the SQL here has none
    out, quote = [], None
    for ch in sql:
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "?":
            out.append("%s")
            continue
        out.append("%%" if ch == "%" else ch)
    return "".join(out)


class _Rows:
    """A statement's rows, read in full while the lock was held: the cursor parts the callers use (no lastrowid: use RETURNING)."""
    def __init__(self, cur=None):
        self._it = iter(cur.fetchall() if cur is not None and cur.description is not None else ())
        self.rowcount, self.description, self.statusmessage = (cur.rowcount, cur.description, cur.statusmessage) if cur else (-1, None, "BEGIN")

    def fetchone(self):
        return next(self._it, None)

    def fetchall(self):
        return list(self._it)

    def __iter__(self):
        return self._it


def _word(sql: str) -> str:
    m = re.match(r"\s*([A-Za-z]+)", sql)
    return m.group(1).upper() if m else ""


class PgConn:
    """LockedConn's surface over one Postgres connection (W): every statement runs and is read to the end under the app's RLock,
    and a thread that opens a transaction keeps the lock until it ends. `in_transaction` is this thread's own transaction only.

    BEGIN (IMMEDIATE or not) is the port of SQLite's write lock: BEGIN, then K_WRITE as the transaction's first statement. The
    only retry anywhere is reconnecting before a BEGIN or a bare statement, when no transaction is open and no handler code ran."""
    dialect = "postgres"
    held = None  # Singleton.alive, set by the Store: a reconnected W runs nothing until this process holds K_SINGLETON again
    bare_writes = 0  # rule 3: INSERT, UPDATE or DELETE that ran outside a transaction, in this process

    def __init__(self, connect, lock, strict: bool = False):
        """`strict`: a write outside a transaction raises (tests) instead of only being logged and counted."""
        self._connect, self._lock, self._owner, self._conn, self._strict = connect, lock, None, None, strict
        self._deadline = DEADLINE_S  # raised for one transaction by SET LOCAL statement_timeout (the purge)

    @property
    def in_transaction(self) -> bool:
        return self._owner == threading.get_ident()

    def raw(self):
        """The live psycopg connection of this thread's open transaction, lent to LangGraph's saver for one move: the saver's
        statements then commit or roll back with the transaction. Never kept past it: a reconnect replaces the connection."""
        if not self.in_transaction:
            raise psycopg.ProgrammingError("the raw connection is lent only inside this thread's own transaction")
        return self._conn

    def _live(self, mine: bool):
        if self._conn is None or self._conn.closed:
            if mine:  # unreachable: _settle frees a lost transaction; kept so a lost one never reconnects into "the same" tx
                raise psycopg.OperationalError("connection lost inside a transaction")
            conn = self._connect()
            try:
                if self.held is not None and not self.held():
                    raise psycopg.OperationalError("K_SINGLETON not held: no statement runs on a reconnected connection")
            except BaseException as e:
                conn.close()
                if isinstance(e, SecondProcess):  # another process took the database; /healthz stops this one
                    raise psycopg.OperationalError(str(e)) from e
                raise
            self._conn = conn
        return self._conn

    def _settle(self, mine: bool) -> None:
        conn = self._conn
        st = conn.info.transaction_status if conn is not None and not conn.closed else pq.TransactionStatus.UNKNOWN
        intx = st in (pq.TransactionStatus.INTRANS, pq.TransactionStatus.INERROR, pq.TransactionStatus.ACTIVE)
        if intx and not mine:  # BEGIN or SAVEPOINT: hold one more count until it ends
            self._lock.acquire()
            self._owner = threading.get_ident()
        elif mine and not intx:  # COMMIT, ROLLBACK, a killed session or a lost socket: the transaction is over either way
            self._owner, self._deadline = None, DEADLINE_S
            self._lock.release()

    def _begin(self, mine: bool) -> _Rows:
        if mine:
            raise psycopg.ProgrammingError("cannot start a transaction within a transaction")
        for attempt in (0, 1):
            conn = self._live(False)
            try:
                with watchdog.guard(conn, self._deadline):
                    conn.execute("BEGIN")
                    conn.execute("SELECT pg_advisory_xact_lock(%s, %s)", lock_key(K_WRITE))
                break
            except psycopg.OperationalError:
                if conn.closed and attempt == 0:  # a socket that died while idle: one fresh connection, nothing has run yet
                    continue
                raise
            finally:
                if not conn.closed and conn.info.transaction_status == pq.TransactionStatus.INERROR:
                    conn.execute("ROLLBACK")  # the K_WRITE wait timed out: no half-open transaction is left behind
        return _Rows()

    def execute(self, sql: str, params=()) -> _Rows:
        with self._lock:
            mine = self._owner == threading.get_ident()
            word = _word(sql)
            try:
                if word == "BEGIN":
                    return self._begin(mine)
                conn = self._live(mine)
                try:
                    started = time.perf_counter()
                    try:
                        with watchdog.guard(conn, self._deadline):
                            rows = _Rows(conn.execute(translate(sql), tuple(params)))
                    finally:  # a COMMIT that fails or hangs is the one worth seeing
                        if word == "COMMIT":
                            otel.observe(__name__, "synapse.callstate.commit", time.perf_counter() - started, unit="s", buckets=otel.FAST_BUCKETS)
                    if m := re.match(r"\s*SET LOCAL statement_timeout\s*=\s*'(\d+)s'", sql, re.I):
                        self._deadline = int(m.group(1)) + DEADLINE_S - 10  # the same margin over the raised server bound
                except psycopg.Error as e:
                    if word == "COMMIT" and conn.closed:
                        raise CommitUnknown(str(e)) from e
                    raise
                if word == "COMMIT" and rows.statusmessage == "ROLLBACK":  # Postgres answers COMMIT of a failed transaction this way
                    raise psycopg.errors.InFailedSqlTransaction("COMMIT rolled back: an earlier statement failed")
                if not mine and (rows.statusmessage or "").split(" ")[0] in ("INSERT", "UPDATE", "DELETE", "MERGE"):
                    self._bare_write(rows.statusmessage)
                return rows
            finally:
                self._settle(mine)

    def _bare_write(self, tag: str) -> None:
        PgConn.bare_writes += 1
        log.error("a write ran outside a transaction (%s): every write belongs in store.tx()", tag)
        if self._strict:
            raise psycopg.ProgrammingError(f"write outside a transaction: {tag}")

    def executemany(self, sql: str, seq) -> None:
        with self._lock:
            mine = self._owner == threading.get_ident()
            try:
                conn = self._live(mine)
                text = translate(sql)
                with conn.cursor() as cur, watchdog.guard(conn, self._deadline):
                    cur.executemany(text, [tuple(p) for p in seq])
            finally:
                self._settle(mine)

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
            self._settle(self._owner == threading.get_ident())


def dialect(conn) -> str:
    return getattr(conn, "dialect", "sqlite")  # a plain sqlite3.Connection (the demo tools) has none


def columns(conn, table: str) -> list[str]:
    """A table's column names in order, on either backend (SQLite's PRAGMA table_info has no Postgres form)."""
    if dialect(conn) == "postgres":
        return [r[0] for r in conn.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() "
                                           "AND table_name = ? ORDER BY ordinal_position", (table,))]
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


def tables(conn) -> set[str]:
    if dialect(conn) == "postgres":
        return {r[0] for r in conn.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()")}
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def add_check(conn, table: str, name: str, expr: str) -> None:
    """A named CHECK constraint, once (Postgres has no ADD CONSTRAINT IF NOT EXISTS). SQLite: none (it cannot add one to a table)."""
    if dialect(conn) == "postgres" and not conn.execute("SELECT 1 FROM pg_constraint WHERE conname = ? AND conrelid = to_regclass(?)",
                                                        (name, table)).fetchone():
        conn.execute(f"ALTER TABLE {table} ADD CONSTRAINT {name} CHECK ({expr})")


def add_unique(conn, name: str, table: str, cols: str, where: str = "") -> None:
    """A unique index the database enforces even if a lock rule is broken (Postgres; SQLite keeps relying on its file lock).
    Existing duplicates make it fail, and with it the start: they need an operator, not a silent skip."""
    if dialect(conn) == "postgres":
        conn.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {name} ON {table}({cols})" + (f" WHERE {where}" if where else ""))


def add_rowid(conn, table: str) -> None:
    """Postgres has no rowid: an identity column of that name keeps insertion order for the queries that sort by it (SQLite: none)."""
    if dialect(conn) == "postgres":
        conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS rowid BIGINT GENERATED BY DEFAULT AS IDENTITY UNIQUE")


@contextlib.contextmanager
def migrating(connect=connect, wait_s: int = 60):
    """K_MIGRATE for the length of the block, on its own autocommit connection: startup DDL and seed run once across processes.
    The block's statements still run in K_WRITE transactions on W; this lock only orders whole startups. Session-scoped, so a
    crash frees it with the socket. Yields that connection, for DDL that cannot run in a transaction (the saver's setup).

    The waiter polls with pg_try_advisory_lock instead of blocking: a blocked lock call is an open transaction, and the
    holder's CREATE INDEX CONCURRENTLY waits for every open transaction, so two starters would deadlock."""
    admin = connect()
    try:
        until = time.monotonic() + wait_s
        key = lock_key(K_MIGRATE)
        while not admin.execute("SELECT pg_try_advisory_lock(%s, %s)", key).fetchone()[0]:
            if time.monotonic() >= until:
                raise psycopg.errors.LockNotAvailable(f"K_MIGRATE still held after {wait_s} s: another startup is migrating")
            time.sleep(0.1)
        yield admin
        admin.execute("SELECT pg_advisory_unlock(%s, %s)", key)
    finally:
        admin.close()


class SecondProcess(RuntimeError):
    """Another call-state process holds K_SINGLETON on this database."""


class Singleton:
    """K_SINGLETON on a dedicated connection, held for the process's life. `alive()` is readiness: False while the connection is
    down; it reconnects and takes the lock again, and raises SecondProcess when another process took it meanwhile."""
    def __init__(self, connect=connect):
        self._connect, self._mu, self._conn, self._closed = connect, threading.Lock(), None, False
        self._take()

    def _take(self) -> None:
        conn = self._connect()
        # a schema (CALLSTATE_PG_SCHEMA: a test, a staging copy) is its own call-state: its singleton is keyed by name, in the
        # one-argument key space, which never meets the two-integer keys
        schema = search_path().get("search_path")
        sql, args = ("SELECT pg_try_advisory_lock(hashtext(%s))", ("callstate-singleton:" + schema,)) if schema else \
            ("SELECT pg_try_advisory_lock(%s, %s)", (KEY_CLASS, K_SINGLETON))
        with watchdog.guard(conn, DEADLINE_S):
            took = conn.execute(sql, args).fetchone()[0]
        if not took:
            conn.close()
            raise SecondProcess("another call-state process holds this database (advisory lock K_SINGLETON)")
        self._conn = conn

    @property
    def backend_pid(self) -> int | None:
        return None if self._conn is None or self._conn.closed else self._conn.info.backend_pid

    def alive(self) -> bool:
        with self._mu:
            if self._closed:  # a closed store's late statement must not take the lock back (from its successor, or in a new schema)
                return False
            try:
                if self._conn is None or self._conn.closed:
                    self._take()
                with watchdog.guard(self._conn, DEADLINE_S):
                    self._conn.execute("SELECT 1")
                return True
            except psycopg.Error:
                if self._conn is not None:
                    self._conn.close()
                self._conn = None
                return False

    def close(self) -> None:
        with self._mu:
            self._closed = True
            if self._conn is not None:
                self._conn.close()
                self._conn = None


def tool_conn(db_path: str, env=os.environ):
    """The connection the operator tools that write the store from outside call-state use (add-customer, seed-callers,
    remove-customer, the reseed's consent grant). Its BEGIN IMMEDIATE is call-state's own write lock on either backend: SQLite's
    file lock (10 s wait), or K_WRITE with the session limits call-state runs with. A tool must not hold it across slow work."""
    if env.get("STORE_BACKEND", "sqlite") == "postgres":
        return PgConn(lambda: connect(env), threading.RLock())
    import sqlite3
    return sqlite3.connect(db_path, timeout=10, isolation_level=None)
