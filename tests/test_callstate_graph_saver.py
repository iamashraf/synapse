"""B2.0: LangGraph's stock sync PostgresSaver bound to W, the store's one connection, inside the store's own transaction.
A rollback leaves no checkpoint, a commit lands the call row and the checkpoint together, the saver's statements run with
W's dumpers, its background thread never takes the app lock, a frozen statement is cut by the client deadline, a kill at
any point leaves row and checkpoint agreeing, and setup() runs at startup under K_MIGRATE. Postgres only."""
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import psycopg
import pytest

pytest.importorskip("langgraph.checkpoint.postgres")

from synapse.callstate import graphexec, graphhost as gh, pgconn
from synapse.callstate.store import Store
from synapse.flow import loader
from statedb import open_db
from test_flowdoc_v2 import doc



@pytest.fixture(autouse=True)
def postgres_only(state_db):
    if os.environ.get("STORE_BACKEND") != "postgres":
        pytest.skip("the saver runs on Postgres only")

ROOT = Path(__file__).resolve().parents[1]
TABLES = ("checkpoints", "checkpoint_writes", "checkpoint_blobs")


@pytest.fixture
def graph_store(monkeypatch, tmp_path):
    monkeypatch.setenv("FLOW_EXEC", "graph")
    s = Store(str(tmp_path / "state.db"))
    yield s
    s.close()


def counts(thread=None):
    with open_db() as c:
        return tuple(c.execute(f"SELECT count(*) FROM {t}" + (" WHERE thread_id = ?" if thread else ""),
                               (thread,) if thread else ()).fetchone()[0] for t in TABLES)


def graph():
    d = doc()
    return gh.GraphCache().get(d, loader.sha256(d)), d


def ctx(d, call_id="c1"):
    return gh.RunCtx(call_id, lambda step, state: None, d)


def row(call_id="c1"):
    return {"id": call_id, "ver": 0}


def save_marker(s, call_id, mark):
    s.conn.execute("CREATE TABLE IF NOT EXISTS b20_mark(id TEXT PRIMARY KEY, mark TEXT)")
    s.conn.execute("INSERT INTO b20_mark VALUES(?, ?) ON CONFLICT(id) DO UPDATE SET mark=excluded.mark", (call_id, mark))


# ---- setup


def test_setup_runs_at_startup_with_the_flag_and_not_without(monkeypatch, tmp_path):
    monkeypatch.delenv("FLOW_EXEC", raising=False)
    Store(str(tmp_path / "a.db")).close()
    with open_db() as c:
        assert "checkpoints" not in pgconn.tables(c)
    monkeypatch.setenv("FLOW_EXEC", "graph")
    Store(str(tmp_path / "b.db")).close()
    with open_db() as c:
        assert set(TABLES) <= pgconn.tables(c)
        from langgraph.checkpoint.postgres import PostgresSaver
        assert c.execute("SELECT count(*), max(v) FROM checkpoint_migrations").fetchone() == (
            len(PostgresSaver.MIGRATIONS), len(PostgresSaver.MIGRATIONS) - 1)


def test_two_bootstraps_at_once_apply_the_migrations_once():
    errors, barrier = [], threading.Barrier(2)

    def boot():
        try:
            barrier.wait()
            with pgconn.migrating() as admin:
                graphexec.setup(admin)
        except Exception as e:  # pragma: no cover - the assertion names it
            errors.append(e)
    ts = [threading.Thread(target=boot) for _ in range(2)]
    [t.start() for t in ts]
    [t.join(60) for t in ts]
    assert errors == []
    from langgraph.checkpoint.postgres import PostgresSaver
    with open_db() as c:
        assert c.execute("SELECT count(*) FROM checkpoint_migrations").fetchone()[0] == len(PostgresSaver.MIGRATIONS)


def test_a_move_without_the_tables_is_a_database_error_not_a_setup(monkeypatch, tmp_path):
    monkeypatch.delenv("FLOW_EXEC", raising=False)
    s = Store(str(tmp_path / "x.db"))  # no setup: the flag was off at startup
    g, d = graph()
    with pytest.raises(psycopg.errors.UndefinedTable), s.tx():
        gh.start(g, graphexec.PgBinder(s.conn), "c1", {"step": d.start, "event": None, "seq": 0}, ctx(d))
    with open_db() as c:
        assert "checkpoints" not in pgconn.tables(c)
    s.close()


def test_the_saver_is_lent_only_inside_this_threads_transaction(graph_store):
    with pytest.raises(psycopg.ProgrammingError):
        graphexec.PgBinder(graph_store.conn).bind(graph()[0])
    with graph_store.tx():
        out = []
        t = threading.Thread(target=lambda: out.append(pytest.raises(psycopg.ProgrammingError, graph_store.conn.raw)))
        t.start()
        t.join()
        assert out and graph_store.conn.raw() is not None


# ---- one transaction


def start(s, d, g, thread="c1", durability=None):
    binder = graphexec.PgBinder(s.conn)
    from synapse.workers.flow_graph import initial_state
    with binder.deadline():
        return gh.start(g, binder, thread, initial_state(d), ctx(d, thread), durability=durability)


def test_a_rollback_leaves_no_checkpoint_row(graph_store):
    g, d = graph()
    with pytest.raises(RuntimeError), graph_store.tx():
        save_marker(graph_store, "c1", "started")
        move = start(graph_store, d, g)
        assert move.next == ("front__wait",)
        raise RuntimeError("the route failed after the run")
    assert counts() == (0, 0, 0)
    with open_db() as c:
        assert "b20_mark" not in pgconn.tables(c)  # created and filled in the rolled-back transaction


def test_a_commit_lands_the_row_and_the_checkpoint_together(graph_store):
    g, d = graph()
    seen = []
    with graph_store.tx():
        save_marker(graph_store, "c1", "front")
        start(graph_store, d, g)
        with open_db() as other:  # another session sees neither before the commit
            seen.append(("checkpoints" in pgconn.tables(other)
                         and other.execute("SELECT count(*) FROM checkpoints").fetchone()[0]))
    assert seen == [0]
    assert counts("c1")[0] >= 1
    with open_db() as c:
        assert c.execute("SELECT mark FROM b20_mark WHERE id='c1'").fetchone()[0] == "front"
    with graph_store.tx():  # the next move resumes from the committed head
        binder = graphexec.PgBinder(graph_store.conn)
        move = gh.dispatch(g, binder, "c1", "handoff_lost_card", ctx(d))
    assert move.next == ("lost_card__wait",) and move.values["v__tries"] == 1 and move.values["v__note"] == "front_done"


@pytest.mark.parametrize("durability", ["exit", "sync"])
def test_the_background_thread_never_takes_the_app_lock_and_lands_before_commit(graph_store, durability):
    g, d = graph()
    takers, real = [], graph_store._tx

    class Recording:
        def acquire(self, *a, **k):
            takers.append(threading.get_ident())
            return real.acquire(*a, **k)

        def release(self):
            real.release()

        __enter__ = lambda self: self.acquire()
        __exit__ = lambda self, *a: self.release()
    graph_store.conn._lock = Recording()
    graph_store._tx = graph_store.conn._lock
    with graph_store.tx():
        start(graph_store, d, g, durability=durability)
        binder = graphexec.PgBinder(graph_store.conn)
        gh.dispatch(g, binder, "c1", "handoff_lost_card", ctx(d), durability=durability)
    assert set(takers) == {threading.get_ident()}
    assert counts("c1")[0] >= 2  # every checkpoint of both moves committed with the transaction
    with graph_store.tx():
        state = graphexec.PgBinder(graph_store.conn).bind(g).get_state({"configurable": {"thread_id": "c1"}})
    assert state.next == ("lost_card__wait",)


def test_every_saver_statement_runs_on_w_with_its_dumpers(graph_store):
    """put, put_writes, get_tuple, list, delete_thread and prune, all on W (its bool and str dumpers registered)."""
    g, d = graph()
    with graph_store.tx():
        for t in ("c1", "c2", "c3"):
            start(graph_store, d, g, thread=t)
            gh.dispatch(g, graphexec.PgBinder(graph_store.conn), t, "handoff_lost_card", ctx(d, t))
    from langgraph.checkpoint.postgres import PostgresSaver
    with graph_store.tx():
        saver = PostgresSaver(graph_store.conn.raw())
        cfg = {"configurable": {"thread_id": "c1"}}
        assert saver.get_tuple(cfg) is not None and len(list(saver.list(cfg))) >= 2
        saver.delete_thread("c2")
    assert counts("c2") == (0, 0, 0)
    # prune opens its own transactions with an isolation level, so it cannot run inside ours: its own connection
    with pgconn.migrating() as admin:
        graphexec.prune(admin, ["c1", "c3"])
    assert counts("c1")[0] == 1
    with graph_store.tx():
        state = graphexec.PgBinder(graph_store.conn).bind(g).get_state({"configurable": {"thread_id": "c1"}})
        assert state.next == ("lost_card__wait",)
        move = gh.dispatch(g, graphexec.PgBinder(graph_store.conn), "c1", "handoff_front_door", ctx(d))
    assert move.next == ("front__wait",) and move.values["v__tries"] == 1  # the pruned head still resumes


def test_durability_exit_and_sync_both_hold_and_are_timed(graph_store):
    g, d = graph()
    out = {}
    for mode in ("exit", "sync"):
        ms = []
        for i in range(20):
            t = f"{mode}-{i}"
            with graph_store.tx():
                start(graph_store, d, g, thread=t, durability=mode)
            t0 = time.perf_counter()
            with graph_store.tx():
                gh.dispatch(g, graphexec.PgBinder(graph_store.conn), t, "handoff_lost_card", ctx(d, t), durability=mode)
            ms.append((time.perf_counter() - t0) * 1000)
        out[mode] = sorted(ms)[len(ms) // 2]
        assert counts(f"{mode}-0")[0] >= 2
    print(f"\nB2.0 move p50 ms: exit {out['exit']:.2f} sync {out['sync']:.2f}")


def test_a_frozen_statement_inside_the_run_is_cut_by_the_client_deadline(graph_store, monkeypatch, clock_bound):
    monkeypatch.setattr(pgconn, "DEADLINE_S", 1.0)
    g, d = graph()
    binder = graphexec.PgBinder(graph_store.conn)

    raw = []

    def slow(step, state):  # stands for a saver statement on a server that stopped answering (nodes may run on a pool thread)
        raw[0].execute("SELECT pg_sleep(30)")
    t0 = time.perf_counter()
    with pytest.raises(psycopg.OperationalError), graph_store.tx():
        raw.append(graph_store.conn.raw())
        with binder.deadline():
            from synapse.workers.flow_graph import initial_state
            gh.start(g, binder, "c1", initial_state(d), gh.RunCtx("c1", slow, d))
    assert not clock_bound or time.perf_counter() - t0 < 20  # cut at the 1 s deadline, far short of the sleep, whatever the machine's load
    assert not graph_store.conn.in_transaction
    graph_store.conn.execute("SELECT 1")  # the next statement reconnects: the lock is free
    with open_db() as c:  # the server learns of the cut socket only when the sleep ends; end it so teardown can drop the schema
        c.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE query = 'SELECT pg_sleep(30)'")


# ---- kill -9 at each point of a move

CHILD = r"""
import os, sys
sys.path[:0] = [{root!r}, {tests!r}]
from synapse.callstate import graphexec, graphhost as gh
from synapse.callstate.store import Store
from synapse.flow import loader
from synapse.workers.flow_graph import initial_state
from test_flowdoc_v2 import doc
point = sys.argv[1]
d = doc(); g = gh.GraphCache().get(d, loader.sha256(d))
s = Store("unused.db")
def pid():  # the parent checks this session, not every one on the server
    open("backend_pid", "w").write(str(s.conn.raw().info.backend_pid))
def kill(at):
    if at == point:
        os.kill(os.getpid(), 9)
def mark(m):
    s.conn.execute("CREATE TABLE IF NOT EXISTS b20_mark(id TEXT PRIMARY KEY, mark TEXT)")
    s.conn.execute("INSERT INTO b20_mark VALUES('c1', ?) ON CONFLICT(id) DO UPDATE SET mark=excluded.mark", (m,))
b = graphexec.PgBinder(s.conn)
ctx = gh.RunCtx("c1", lambda step, state: kill("in_node"), d)
if point == "first":
    with s.tx():
        mark("front"); gh.start(g, b, "c1", initial_state(d), ctx)
    sys.exit(0)
with s.tx():
    pid()
    kill("after_begin")
    mark("lost_card")
    kill("after_row")
    gh.dispatch(g, b, "c1", "handoff_lost_card", ctx)
    kill("after_run")
    os.kill(os.getpid(), 9) if point == "before_commit" else None
kill("after_commit")
"""


@pytest.mark.parametrize("point", ["after_begin", "after_row", "in_node", "after_run", "before_commit", "after_commit"])
def test_a_kill_at_any_point_leaves_row_and_checkpoint_agreeing(graph_store, point, tmp_path):
    graph_store.close()
    code = CHILD.format(root=str(ROOT), tests=str(ROOT / "tests"))
    env = dict(os.environ)
    run = lambda arg: subprocess.run([sys.executable, "-c", code, arg], cwd=tmp_path, env=env, capture_output=True,
                                     text=True, timeout=120)
    first = run("first")
    assert first.returncode == 0, first.stderr[-1500:]
    r = run(point)
    assert r.returncode == -9, r.stderr[-1500:]
    s = Store(str(tmp_path / "again.db"))
    try:
        with s.tx():
            head = graphexec.PgBinder(s.conn).bind(graph()[0]).get_state({"configurable": {"thread_id": "c1"}})
        with open_db() as c:
            mark = c.execute("SELECT mark FROM b20_mark WHERE id='c1'").fetchone()[0]
            pid = int((tmp_path / "backend_pid").read_text())
            deadline = time.monotonic() + 15  # the server drops a killed client's session when it reads the closed socket
            while c.execute("SELECT 1 FROM pg_stat_activity WHERE pid = ?", (pid,)).fetchone() and time.monotonic() < deadline:
                time.sleep(0.05)
            left = c.execute("SELECT state FROM pg_stat_activity WHERE pid = ?", (pid,)).fetchone()
        landed = point == "after_commit"
        assert (mark, head.next) == (("lost_card", ("lost_card__wait",)) if landed else ("front", ("front__wait",)))
        assert left is None  # the killed move's session, and with it any open transaction, is gone
    finally:
        s.close()
