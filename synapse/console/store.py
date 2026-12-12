"""One SQLite file for the console's state (users, sessions, login throttling, tools, reviews, feedback, call opens and more): mode 0600 in a 0700 directory."""
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from synapse.ids import STAFF_ID, STAFF_PREFIX

USERS = """CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE,
  role TEXT NOT NULL CHECK(role IN ('agent','supervisor','flow_designer','admin','superuser')),
  pwhash TEXT NOT NULL, disabled INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL,
  must_change_password INTEGER NOT NULL DEFAULT 0, staff_id TEXT UNIQUE,
  roles TEXT NOT NULL DEFAULT '', demo INTEGER NOT NULL DEFAULT 0);  -- `role` is the highest of `roles` (comma list, highest first)
"""
SCHEMA = USERS + """CREATE TABLE IF NOT EXISTS invites(user_id INTEGER PRIMARY KEY, code_hash TEXT NOT NULL, expires_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS counters(prefix TEXT PRIMARY KEY, n INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS teams(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, supervisor_user_id INTEGER);
CREATE TABLE IF NOT EXISTS team_members(user_id INTEGER PRIMARY KEY, team_id INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(
  id_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL, csrf TEXT NOT NULL, created_at REAL NOT NULL, last_seen REAL NOT NULL);
CREATE TABLE IF NOT EXISTS tools(
  name TEXT PRIMARY KEY, title TEXT NOT NULL, connector TEXT,
  state TEXT NOT NULL CHECK(state IN ('draft','approved','canary','active')), created_by TEXT NOT NULL, created_at REAL NOT NULL,
  canary_share INTEGER NOT NULL DEFAULT 0, canary_calls TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS devices(dev_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS review_scores(
  call_id TEXT PRIMARY KEY, scorecard TEXT NOT NULL, scored_by TEXT NOT NULL, scored_at REAL NOT NULL, version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS lockout(
  user TEXT NOT NULL, dev TEXT NOT NULL, fails INTEGER NOT NULL, window_start REAL NOT NULL, until REAL NOT NULL,
  PRIMARY KEY(user, dev));
CREATE TABLE IF NOT EXISTS stepup_grants(
  sid_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL, digest TEXT NOT NULL, expires_at REAL NOT NULL);  -- stepup.py
CREATE TABLE IF NOT EXISTS review_feedback(
  id INTEGER PRIMARY KEY, actor_type TEXT NOT NULL, actor_id TEXT NOT NULL, version TEXT, call_id TEXT, turn INTEGER,
  source TEXT NOT NULL, code TEXT NOT NULL, note TEXT NOT NULL, score INTEGER, improve INTEGER NOT NULL DEFAULT 0,
  author TEXT NOT NULL, author_role TEXT NOT NULL, at REAL NOT NULL);  -- prompts_api.py: one review record for any actor; only prompts write it now
CREATE TABLE IF NOT EXISTS prompt_releases(
  id INTEGER PRIMARY KEY, agent TEXT NOT NULL, action TEXT NOT NULL CHECK(action IN ('promote','rollback')), from_version TEXT,
  to_version TEXT NOT NULL, actor TEXT NOT NULL, role TEXT NOT NULL, reason TEXT NOT NULL, gate_sha TEXT, approvals TEXT NOT NULL,
  at REAL NOT NULL);  -- prompts_api.py: the Release event; reason is masked
CREATE TABLE IF NOT EXISTS prompt_approvals(
  id INTEGER PRIMARY KEY, agent TEXT NOT NULL, version TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('request','approve')),
  version_sha TEXT NOT NULL, gate_sha TEXT NOT NULL, approver TEXT NOT NULL, at REAL NOT NULL, stepup_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS call_opens(call_id TEXT PRIMARY KEY, at REAL NOT NULL);
"""


def connect(path: Path) -> sqlite3.Connection:
    c = sqlite3.connect(path, timeout=5, isolation_level=None)
    c.execute("PRAGMA busy_timeout=5000")
    c.execute("PRAGMA journal_mode=DELETE")
    c.execute("PRAGMA synchronous=FULL")
    return c


@contextmanager
def tx(path: Path):
    """One immediate transaction on a short-lived connection (safe across request threads and processes)."""
    with closing(connect(path)) as c:
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
            c.execute("COMMIT")
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise


@contextmanager
def read(path: Path):
    """A short-lived connection for selects: no BEGIN IMMEDIATE, so a read never queues behind the one write lock."""
    with closing(connect(path)) as c:
        yield c


PREFIX = STAFF_PREFIX


def next_staff_id(c, role: str) -> str:
    """The next id for the role's prefix, from the counters table: never reused (no user is ever deleted)."""
    p = PREFIX[role]
    c.execute("INSERT INTO counters VALUES(?,1) ON CONFLICT(prefix) DO UPDATE SET n=n+1", (p,))
    return f"{p}-{c.execute('SELECT n FROM counters WHERE prefix=?', (p,)).fetchone()[0]:04d}"


def _migrate(c) -> None:
    """An old users table (no staff_id; role CHECK without superuser) is rebuilt once; staff ids follow creation order."""
    if any(r[1] == "roles" for r in c.execute("PRAGMA table_info(users)")):
        return
    c.execute("BEGIN IMMEDIATE")
    c.execute("ALTER TABLE users RENAME TO users_old")
    c.execute(USERS.replace("IF NOT EXISTS ", ""))
    for uid, name, role, pw, dis, at in c.execute("SELECT * FROM users_old ORDER BY id").fetchall():
        c.execute("INSERT INTO users(id, name, role, pwhash, disabled, created_at, staff_id, roles) VALUES(?,?,?,?,?,?,?,?)",
                  (uid, name, role, pw, dis, at, next_staff_id(c, role), role))
    c.execute("DROP TABLE users_old")
    c.execute("COMMIT")


def _widen_role_check(c) -> None:
    """A users table whose role CHECK predates flow_designer is rebuilt once: every row and column kept as it was
    (ids, staff ids, hashes, sessions untouched). SQLite cannot alter a CHECK in place."""
    c.execute("BEGIN IMMEDIATE")
    try:
        if "'flow_designer'" not in c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='users'").fetchone()[0]:
            cols = ", ".join(r[1] for r in c.execute("PRAGMA table_info(users)"))
            c.execute("ALTER TABLE users RENAME TO users_old")
            c.execute(USERS.replace("IF NOT EXISTS ", ""))
            c.execute(f"INSERT INTO users({cols}) SELECT {cols} FROM users_old")
            c.execute("DROP TABLE users_old")
        c.execute("COMMIT")
    except BaseException:
        if c.in_transaction:
            c.execute("ROLLBACK")
        raise


def init(data_dir: Path) -> Path:
    data_dir = Path(data_dir)
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(data_dir, 0o700)
    path = data_dir / "console.sqlite3"
    os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
    os.chmod(path, 0o600)
    with closing(connect(path)) as c:
        c.executescript("CREATE TABLE IF NOT EXISTS counters(prefix TEXT PRIMARY KEY, n INTEGER NOT NULL);")
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='users'").fetchone():
            _migrate(c)
        c.executescript(SCHEMA)
        for table, col, ddl in (("users", "demo", "INTEGER NOT NULL DEFAULT 0"), ("teams", "supervisor_user_id", "INTEGER"),
                                ("tools", "canary_share", "INTEGER NOT NULL DEFAULT 0"), ("tools", "canary_calls", "TEXT NOT NULL DEFAULT '[]'")):
            if not any(r[1] == col for r in c.execute(f"PRAGMA table_info({table})")):
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
        _widen_role_check(c)
        # the staff id shape is the person key on the wire, so no login name may look like one
        for (name,) in c.execute("SELECT name FROM users").fetchall():
            if STAFF_ID.fullmatch(name):
                raise RuntimeError(f"user name {name!r} is shaped like a staff id: rename it before starting")
        # one-off and idempotent: an author stored as the internal user id becomes the staff id (a data column, not a signed row)
        c.execute("UPDATE tools SET created_by=(SELECT staff_id FROM users WHERE users.id=CAST(tools.created_by AS INTEGER)) "
                  "WHERE CAST(created_by AS TEXT) GLOB '[0-9]*' AND EXISTS(SELECT 1 FROM users WHERE users.id=CAST(tools.created_by AS INTEGER) AND staff_id IS NOT NULL)")
    return path
