"""B1.0: the Postgres behaviour the call-state store's lock design rests on, proven on a real server.

Opt-in: set CALLSTATE_PG_HOST, CALLSTATE_PG_PORT, CALLSTATE_PG_DBNAME, CALLSTATE_PG_USER and CALLSTATE_PG_PASSWORD_FILE to a
throwaway server (never the live one). Each check prints what it saw, so `pytest -s` is the B1.0 record."""
import os
import threading
import time

import pytest

from synapse.callstate import pgconn

pytestmark = pytest.mark.skipif(not os.environ.get("CALLSTATE_PG_HOST"), reason="no throwaway Postgres (CALLSTATE_PG_HOST)")
KEY = (pgconn.KEY_CLASS, 900)  # outside the call-state keys: these checks never meet a store's lock


def _status(conn) -> str:
    return conn.info.transaction_status.name


def test_lock_timeout_bounds_an_advisory_lock_wait():
    import psycopg
    holder, waiter = pgconn.connect(), pgconn.connect(limits={"lock_timeout": "1s"})
    try:
        holder.execute("BEGIN")
        holder.execute("SELECT pg_advisory_xact_lock(%s, %s)", KEY)
        waiter.execute("BEGIN")
        t0 = time.monotonic()
        with pytest.raises(psycopg.errors.LockNotAvailable) as e:
            waiter.execute("SELECT pg_advisory_xact_lock(%s, %s)", KEY)
        waited = time.monotonic() - t0
        print(f"\nB1.0 lock_timeout=1s on pg_advisory_xact_lock: {type(e.value).__name__} sqlstate={e.value.sqlstate} after {waited:.2f}s")
        assert 0.9 < waited < 2.5
        assert _status(waiter) == "INERROR"  # the transaction is poisoned: only ROLLBACK helps
        waiter.execute("ROLLBACK")
        holder.execute("COMMIT")  # the xact lock ends with the transaction
        waiter.execute("BEGIN")
        waiter.execute("SELECT pg_advisory_xact_lock(%s, %s)", KEY)
        waiter.execute("COMMIT")
    finally:
        holder.close(), waiter.close()


def test_idle_in_transaction_kill_frees_the_xact_lock():
    import psycopg
    idle, other = pgconn.connect(limits={"idle_in_transaction_session_timeout": "1s"}), pgconn.connect(limits={"lock_timeout": "3s"})
    try:
        idle.execute("BEGIN")
        idle.execute("SELECT pg_advisory_xact_lock(%s, %s)", KEY)
        time.sleep(1.6)
        with pytest.raises(psycopg.errors.IdleInTransactionSessionTimeout) as e:  # an InternalError, not an OperationalError
            idle.execute("SELECT 1")
        print(f"\nB1.0 idle 1s then a statement: {type(e.value).__mro__[1].__name__}.{type(e.value).__name__} sqlstate={e.value.sqlstate}; status={_status(idle)} closed={idle.closed} broken={idle.broken}")
        assert idle.closed
        t0 = time.monotonic()
        other.execute("BEGIN")
        other.execute("SELECT pg_advisory_xact_lock(%s, %s)", KEY)  # free: the killed session's transaction ended
        other.execute("COMMIT")
        print(f"B1.0 the lock was free again after the kill: took {time.monotonic() - t0:.3f}s")
    finally:
        idle.close(), other.close()


def test_transaction_timeout_caps_a_busy_transaction(clock_bound):
    import psycopg
    conn = pgconn.connect(limits={"transaction_timeout": "1s", "idle_in_transaction_session_timeout": "0"})
    try:
        conn.execute("BEGIN")
        t0 = time.monotonic()
        with pytest.raises(psycopg.errors.TransactionTimeout) as e:
            conn.execute("SELECT pg_sleep(3)")
        print(f"\nB1.0 transaction_timeout=1s around pg_sleep(3): {type(e.value).__mro__[1].__name__}.{type(e.value).__name__} sqlstate={e.value.sqlstate} after {time.monotonic() - t0:.2f}s closed={conn.closed}")
        assert not clock_bound or time.monotonic() - t0 < 2.5
    finally:
        conn.close()


def test_statement_timeout_and_set_local():
    import psycopg
    conn = pgconn.connect(limits={"statement_timeout": "500ms"})
    try:
        with pytest.raises(psycopg.errors.QueryCanceled):
            conn.execute("SELECT pg_sleep(1)")
        conn.execute("BEGIN")
        conn.execute("SET LOCAL statement_timeout = '3s'")  # the purge's raise lasts one transaction
        conn.execute("SELECT pg_sleep(1)")
        conn.execute("COMMIT")
        assert conn.execute("SHOW statement_timeout").fetchone()[0] == "500ms"
        print("\nB1.0 statement_timeout 500ms cancels pg_sleep(1); SET LOCAL 3s lets it run and ends with the transaction")
    finally:
        conn.close()


def test_session_limits_arrive_as_startup_options():
    conn = pgconn.connect()
    try:
        got = {k: conn.execute(f"SHOW {k}").fetchone()[0] for k in pgconn.SESSION_LIMITS}
        print(f"\nB1.0 session limits as seen by the server: {got}")
        assert got == {k: v for k, v in pgconn.SESSION_LIMITS.items()}
        assert conn.autocommit and _status(conn) == "IDLE"
    finally:
        conn.close()


def test_savepoint_trap_needs_autocommit():
    import psycopg
    off = psycopg.connect(autocommit=False, **pgconn.settings())
    on = pgconn.connect()
    try:
        off.execute("SELECT 1")
        on.execute("SELECT 1")
        print(f"\nB1.0 after a bare read: autocommit off -> {_status(off)}, autocommit on -> {_status(on)}")
        assert _status(off) == "INTRANS" and _status(on) == "IDLE"
    finally:
        off.close(), on.close()


def test_failed_statement_poisons_the_transaction_until_rollback_to_savepoint():
    import psycopg
    conn = pgconn.connect()
    try:
        conn.execute("BEGIN")
        conn.execute("SAVEPOINT s")
        with pytest.raises(psycopg.errors.DivisionByZero):
            conn.execute("SELECT 1/0")
        assert _status(conn) == "INERROR"
        conn.execute("ROLLBACK TO s")
        assert _status(conn) == "INTRANS"
        conn.execute("SELECT 1")
        conn.execute("ROLLBACK")
        print("\nB1.0 an error makes the transaction INERROR; ROLLBACK TO a savepoint makes it usable again")
    finally:
        conn.close()


def test_one_connection_handed_between_threads_under_one_lock():
    """The store's use: one connection, any thread, one at a time under the app lock; a transaction can open on one thread
    and end on the same thread while others wait."""
    conn, lock = pgconn.connect(), threading.RLock()
    conn.execute("CREATE TEMP TABLE handoff(n int, thread bigint)")
    errors, rounds = [], 200

    def work(i):
        try:
            for n in range(rounds):
                with lock:
                    conn.execute("BEGIN")
                    conn.execute("SELECT pg_advisory_xact_lock(%s, %s)", KEY)
                    conn.execute("INSERT INTO handoff VALUES(%s, %s)", (n, threading.get_ident()))
                    conn.execute("COMMIT" if n % 7 else "ROLLBACK")
                    assert _status(conn) == "IDLE"
        except BaseException as e:  # noqa: BLE001 - reported below
            errors.append(e)
    threads = [threading.Thread(target=work, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    try:
        n, distinct = conn.execute("SELECT count(*), count(DISTINCT thread) FROM handoff").fetchone()
        kept = sum(1 for k in range(rounds) if k % 7) * 8
        print(f"\nB1.0 8 threads x {rounds} transactions on one connection: rows {n} (expected {kept}), threads {distinct}, errors {errors[:1]}")
        assert not errors and n == kept and distinct == 8
    finally:
        conn.close()


def test_terminated_backend_reports_broken_not_idle():
    """A dead socket mid-transaction: what the owner sees, so it can free the app lock."""
    import psycopg
    victim, admin = pgconn.connect(), pgconn.connect()
    try:
        victim.execute("BEGIN")
        pid = victim.info.backend_pid
        admin.execute("SELECT pg_terminate_backend(%s)", (pid,))
        with pytest.raises(psycopg.OperationalError) as e:
            victim.execute("SELECT 1")
        print(f"\nB1.0 terminated mid-transaction: {type(e.value).__name__}; status={_status(victim)} closed={victim.closed} broken={victim.broken}")
        assert victim.closed and _status(victim) == "UNKNOWN"
        with pytest.raises(psycopg.OperationalError):
            victim.execute("ROLLBACK")
    finally:
        victim.close(), admin.close()


def test_status_tag_shows_writes():
    conn = pgconn.connect()
    try:
        conn.execute("CREATE TEMP TABLE tag(n int)")
        cur = conn.execute("INSERT INTO tag VALUES(1),(2)")
        upd = conn.execute("UPDATE tag SET n=3 WHERE n=1")
        sel = conn.execute("SELECT * FROM tag")
        print(f"\nB1.0 status tags: {cur.statusmessage!r} {upd.statusmessage!r} {sel.statusmessage!r}; insert has lastrowid: {hasattr(cur, 'lastrowid')}")
        assert cur.statusmessage == "INSERT 0 2" and not hasattr(cur, "lastrowid")
    finally:
        conn.close()
