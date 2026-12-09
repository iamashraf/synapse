"""Call-state's Postgres locks across processes (lock-design B1.2, B1.3): K_SINGLETON, K_WRITE against outside tools and other
processes, lock_timeout as a 503, readiness, and the event cursor (I1) with two writer processes.

Runs only with STORE_BACKENDS=postgres and the CALLSTATE_PG_* keys of a throwaway server (tests/conftest.py)."""
import os
import subprocess
import sys
import threading
import time

import psycopg
import pytest
from fastapi.testclient import TestClient

from synapse.callstate import demo_seed, pgconn
from synapse.callstate.app import create_app
from synapse.callstate.store import Store

ORIGIN = "http://127.0.0.1:8800"
ENV = {"SYNAPSE_DEMO_SEED": "1"}


@pytest.fixture(autouse=True)
def postgres_only():
    if os.environ.get("STORE_BACKEND") != "postgres":
        pytest.skip("Postgres locks: run with STORE_BACKENDS=postgres")


class Disp:
    def dispatch(self, agent_name, room, metadata):
        pass

    def delete_room(self, room):
        pass


def app_client(tmp_path):
    app = create_app(dispatcher=Disp(), audit_path=str(tmp_path / "a.jsonl"), watch=False)
    return app, TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})


def hold_k_write(seconds: float, ready: threading.Event):
    """Another session holds K_WRITE, as an outside tool or a second process would."""
    conn = pgconn.connect()
    try:
        conn.execute("BEGIN; SELECT pg_advisory_xact_lock(%d, %d)" % pgconn.lock_key(pgconn.K_WRITE))
        ready.set()
        time.sleep(seconds)
        conn.execute("COMMIT")
    finally:
        conn.close()


def py(code: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", code], env=os.environ.copy(), capture_output=True, text=True, timeout=60)


def test_a_schema_is_its_own_write_lock_as_it_is_its_own_singleton(monkeypatch):
    """Call-states on different schemas of one database (parallel tests, a staging copy) never wait for one another's K_WRITE."""
    mine = pgconn.lock_key(pgconn.K_WRITE)
    with monkeypatch.context() as m:
        m.setenv("CALLSTATE_PG_SCHEMA", "t_" + "0" * 32)
        other = pgconn.lock_key(pgconn.K_WRITE)
        m.delenv("CALLSTATE_PG_SCHEMA")
        assert pgconn.lock_key(pgconn.K_WRITE) == (pgconn.KEY_CLASS, pgconn.K_WRITE)  # no schema: the one call-state's key, as before
    assert mine != other and mine[1] == other[1] == pgconn.K_WRITE
    ready = threading.Event()
    t = threading.Thread(target=hold_k_write, args=(3, ready))
    t.start()
    assert ready.wait(10)
    conn = pgconn.connect(limits={"lock_timeout": "500ms"})
    try:
        conn.execute("BEGIN; SELECT pg_advisory_xact_lock(%d, %d); COMMIT" % other)  # the other schema's lock is free meanwhile
        with pytest.raises(psycopg.errors.LockNotAvailable):
            conn.execute("BEGIN; SELECT pg_advisory_xact_lock(%d, %d)" % mine)  # this schema's is held
    finally:
        conn.close()
        t.join()


def test_a_second_process_is_refused_at_start(tmp_path):
    app, _ = app_client(tmp_path)
    r = py("from synapse.callstate.store import Store\nStore('unused')")
    assert r.returncode != 0 and "SecondProcess" in r.stderr and "K_SINGLETON" in r.stderr
    assert app.state.store.ready()


def test_readiness_follows_the_singleton_connection(tmp_path):
    app, c = app_client(tmp_path)
    assert c.get("/healthz").status_code == 200
    admin = pgconn.connect()
    try:
        pid = app.state.store._singleton.backend_pid
        assert admin.execute("SELECT pg_terminate_backend(%s)", (pid,)).fetchone() == (True,)
        assert c.get("/healthz").status_code == 503  # the lost connection is found by the probe
        assert c.get("/healthz").status_code == 200  # the next probe reconnects and takes K_SINGLETON again
        r = py("from synapse.callstate.store import Store\nStore('unused')")
        assert "SecondProcess" in r.stderr  # held again
    finally:
        admin.close()


def test_a_closed_store_never_takes_k_singleton_again(tmp_path):
    """Its late statements (a thread still running, the old store after a take-over) fail; they never re-take the lock."""
    store = Store("unused")
    store.close()
    with pytest.raises(psycopg.OperationalError, match="K_SINGLETON not held"):
        store.conn.execute("SELECT 1")
    assert not store.ready()
    r = py("from synapse.callstate.store import Store\nStore('unused')")
    assert r.returncode == 0, r.stderr  # free for the next owner


def test_a_route_answers_503_within_the_lock_timeout_and_then_recovers(tmp_path):
    _, c = app_client(tmp_path)
    ready = threading.Event()
    t = threading.Thread(target=hold_k_write, args=(7, ready))
    t.start()
    ready.wait(5)
    t0 = time.monotonic()
    r = c.post("/calls")
    waited = time.monotonic() - t0
    t.join()
    assert r.status_code == 503 and r.json() == {"detail": "state unavailable"}
    assert 4.5 < waited < 6.5, waited  # lock_timeout 5 s, not the holder's 7 s
    assert c.post("/calls").status_code == 200


def test_an_outside_tool_waits_for_call_states_write_then_writes(tmp_path):
    app, _ = app_client(tmp_path)
    store, out = app.state.store, str(tmp_path / "seed")
    held, done = threading.Event(), threading.Event()

    def call_state_write():
        with store.tx():  # a mutate's transaction: K_WRITE until COMMIT
            held.set()
            time.sleep(1.5)
        done.set()
    t = threading.Thread(target=call_state_write)
    t.start()
    held.wait(5)
    t0 = time.monotonic()
    cid = demo_seed.add_customer("unused", out, "Gus Demo", env=ENV, write_section=lambda *a: None)
    t.join()
    assert done.is_set() and time.monotonic() - t0 > 1.0  # it waited for the commit
    assert store.conn.execute("SELECT added_demo FROM customers WHERE id=?", (cid,)).fetchone() == (1,)


def test_an_outside_tool_behind_a_long_holder_times_out_cleanly(tmp_path, capsys, monkeypatch):
    app_client(tmp_path)
    ready = threading.Event()
    t = threading.Thread(target=hold_k_write, args=(7, ready))
    t.start()
    ready.wait(5)
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    t0 = time.monotonic()
    rc = demo_seed.add_main(["--name", "Hal Demo", "--out", str(tmp_path / "seed"), "--db", "unused"])
    waited = time.monotonic() - t0
    t.join()
    err = capsys.readouterr().err
    assert rc == 1 and "LockNotAvailable" in err and "nothing was changed" in err
    assert 4.5 < waited < 6.5, waited


WRITER = """
import sys, time
from synapse.callstate import pgconn
c = pgconn.tool_conn("unused")
for i in range(int(sys.argv[1])):
    c.execute("BEGIN")
    c.execute("INSERT INTO call_events(call_id, trace_id, at, kind, data) VALUES(?,?,?,?,?)",
              (sys.argv[2], None, "2026-12-06T00:00:00Z", "call.signal", "{}"))
    time.sleep(0.002)  # the row is drawn, not yet committed: a later id must not commit first
    c.execute("COMMIT")
c.close()
"""


def test_the_event_cursor_skips_nothing_with_two_writer_processes(tmp_path):
    app, _ = app_client(tmp_path)
    store, n = app.state.store, 150
    procs = [subprocess.Popen([sys.executable, "-c", WRITER, str(n), f"w{i}"], env=os.environ.copy()) for i in range(2)]
    seen, after = [], store.last_seq()
    while any(p.poll() is None for p in procs):
        rows, after, _ = store.events_after(after, 1000)
        seen += [r["seq"] for r in rows if r["call_id"] in ("w0", "w1")]
    rows, after, _ = store.events_after(after, 1000)
    seen += [r["seq"] for r in rows if r["call_id"] in ("w0", "w1")]
    assert all(p.returncode == 0 for p in procs)
    committed = [r[0] for r in store.conn.execute("SELECT seq FROM call_events WHERE call_id IN ('w0','w1') ORDER BY seq")]
    assert len(committed) == 2 * n and seen == committed  # every row seen once, in order: none committed behind the cursor
