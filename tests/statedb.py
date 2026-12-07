"""A raw connection to the current test's state database, on either store backend. Not a test."""
import contextlib
import os
import sqlite3
import threading

from synapse.callstate import pgconn, store


@contextlib.contextmanager
def open_db(path=None):
    """Autocommit on both backends. `path` is the SQLite file (default STATE_DB); Postgres has the test's one schema."""
    if os.environ.get("STORE_BACKEND") == "postgres":
        conn = pgconn.PgConn(pgconn.connect, threading.RLock())
    else:
        conn = sqlite3.connect(path or os.environ["STATE_DB"], isolation_level=None)
    try:
        yield conn
    finally:
        conn.close()


def one(sql, params=(), path=None):
    with open_db(path) as c:
        return c.execute(sql, params).fetchone()


def dump(path=None) -> str:
    """Every row of every table as text, for "this secret is nowhere at rest" checks."""
    with open_db(path) as c:
        return rows_text(c)


def rows_text(conn) -> str:
    return "\n".join(f"{t} {tuple(r)!r}" for t in sorted(pgconn.tables(conn)) for r in conn.execute(f"SELECT * FROM {t}").fetchall())


def fresh() -> None:
    """For a test that builds a second world: SQLite gets one by using another file; Postgres has one schema, so empty it
    (every store opened so far is closed)."""
    if os.environ.get("STORE_BACKEND") != "postgres":
        return
    store.close_all()
    schema = pgconn.search_path()["search_path"]  # the state_db fixture's throwaway schema; KeyError without one
    with open_db() as c:
        c.execute(f"DROP SCHEMA {schema} CASCADE")
        c.execute(f"CREATE SCHEMA {schema}")
