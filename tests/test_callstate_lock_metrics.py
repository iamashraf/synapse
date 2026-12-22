"""Call-state's lock, gate, commit and fsync metrics: outermost-release semantics, bounded labels, 1 ms to 10 s buckets, small cost."""
import contextvars
import threading
import time

import anyio
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from synapse import otel
from synapse.callstate import pgconn, timedlock
from synapse.callstate.timedlock import WaitTimedRLock
from tests.test_audit_chain import event, make_chain
from tests.test_otel_metrics import points, t  # noqa: F401 (fixture)

HOLD, WAIT, GATE = "synapse.callstate.lock_hold", "synapse.callstate.lock_wait", "synapse.callstate.gate_duration"


def attrs(p):
    return dict(p.attributes)


def test_a_reentrant_take_records_one_hold_at_the_outermost_release(t):
    lock = WaitTimedRLock()
    with lock:
        with lock:
            time.sleep(0.01)
        assert points(t, HOLD) == []  # the inner release is not a release of the lock
    [p] = points(t, HOLD)
    assert p.count == 1 and p.sum >= 0.01 and attrs(p) == {"synapse.lock.site": "background"}


def test_an_exception_releases_the_lock_and_records_the_hold(t):
    lock = WaitTimedRLock()
    with pytest.raises(ValueError):
        with lock:
            raise ValueError
    assert not lock._is_owned() and lock._depth == 0
    [p] = points(t, HOLD)
    assert p.count == 1


def test_releasing_a_lock_nobody_holds_raises_and_records_nothing(t):
    lock = WaitTimedRLock()
    with pytest.raises(RuntimeError):
        lock.release()
    assert lock._depth == 0 and points(t, HOLD) == []


def test_a_wait_and_a_hold_carry_the_route_that_took_the_lock(t):
    app = FastAPI()
    app.add_middleware(timedlock.SiteScope)
    lock = WaitTimedRLock()

    @app.get("/calls/{call_id}/state")
    def state(call_id: str):
        with lock:
            return {"site": timedlock.site()}

    with TestClient(app) as c:
        assert c.get("/calls/abc123/state").json() == {"site": "GET /calls/{call_id}/state"}
        assert c.get("/nowhere").status_code == 404
    [p] = points(t, HOLD)
    assert attrs(p) == {"synapse.lock.site": "GET /calls/{call_id}/state"}  # a template, never the id
    held, go = threading.Event(), threading.Event()

    def holder():
        with lock:
            held.set()
            go.wait(2)

    th = threading.Thread(target=holder)
    th.start()
    held.wait(2)
    threading.Timer(0.03, go.set).start()
    with lock:
        pass
    th.join()
    [w] = points(t, WAIT)
    assert w.count == 1 and attrs(w) == {"synapse.lock.site": "background", "synapse.lock.outcome": "got"}


def contend(lock, hold_for, waiter):
    """A holder keeps the lock `hold_for` seconds; `waiter` runs on this thread once the holder has it."""
    held = threading.Event()

    def holder():
        with lock:
            held.set()
            time.sleep(hold_for)

    th = threading.Thread(target=holder)
    th.start()
    held.wait(2)
    try:
        return waiter()
    finally:
        th.join()


def test_a_timed_out_acquire_records_one_timeout_wait_and_no_hold_and_leaves_the_lock_usable(t):
    lock = WaitTimedRLock()
    assert contend(lock, 0.15, lambda: lock.acquire(timeout=0.03)) is False
    [w] = points(t, WAIT)
    assert w.count == 1 and w.sum >= 0.02 and attrs(w)["synapse.lock.outcome"] == "timeout"
    assert lock._depth == 0 and not lock._is_owned()
    [h] = points(t, HOLD)  # the holder's own, not the refused waiter's
    assert h.count == 1
    with lock:
        pass
    assert points(t, HOLD)[0].count == 2


def test_no_metric_work_runs_while_the_lock_is_held_and_the_wait_is_not_part_of_the_hold(t, monkeypatch):
    lock = WaitTimedRLock()
    owned_when_labelled = []
    real = timedlock.label
    monkeypatch.setattr(timedlock, "label", lambda scope: owned_when_labelled.append(lock._is_owned()) or real(scope))

    def waiter():
        with lock:
            assert points(t, WAIT) == []  # the wait is recorded once the lock is released
            time.sleep(0.01)

    contend(lock, 0.1, waiter)
    [w] = points(t, WAIT)
    assert w.count == 1 and w.sum >= 0.05 and attrs(w)["synapse.lock.outcome"] == "got"
    [h] = points(t, HOLD)
    assert h.count == 2 and h.min < 0.05  # the waiter's hold starts at the grant, so the 0.1 s wait is not in it
    assert owned_when_labelled and not any(owned_when_labelled)


def test_work_that_outlives_its_request_is_background(t):
    seen = {}

    async def app(scope, receive, send):
        seen["ctx"] = contextvars.copy_context()
        scope["route"] = type("R", (), {"path": "/x"})()
        seen["during"] = timedlock.site()

    anyio.run(timedlock.SiteScope(app), {"type": "http", "method": "GET"}, None, None)
    assert seen["during"] == "GET /x"
    assert seen["ctx"].run(timedlock.site) == "background"


def test_a_route_behind_the_real_middleware_stack_keeps_its_label(t, tmp_path):
    from synapse.callstate.app import create_app
    from synapse.callstate.limits import InMemoryCallLimiter

    class Dispatcher:
        def dispatch(self, agent_name, room, metadata):
            pass

    app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "audit.jsonl"), state_db=str(tmp_path / "state.db"),
                     limiter=InMemoryCallLimiter(1000, 60.0, 10, 600.0, 100, 10))
    origin = "http://127.0.0.1:8800"
    with TestClient(app, base_url=origin, headers={"Origin": origin}) as c:
        assert c.post("/calls", json={"channel": "chat"}).status_code == 200
    sites = {attrs(p)["synapse.lock.site"] for p in points(t, HOLD)}
    assert "POST /calls" in sites and "unrouted" not in sites


def test_the_site_label_set_is_bounded_and_shaped(t):
    for i in range(otel.CAPS["synapse.lock.site"] + 20):
        otel.observe("x", HOLD, 0.001, {"synapse.lock.site": f"GET /r{i}"}, unit="s")
    otel.observe("x", HOLD, 0.001, {"synapse.lock.site": "GET /calls/C1001 4821"}, unit="s")  # a space: not a template
    sites = {attrs(p)["synapse.lock.site"] for p in points(t, HOLD)}
    assert len(sites) == otel.CAPS["synapse.lock.site"] + 1 and "other" in sites and "GET /calls/C1001 4821" not in sites


def test_the_buckets_span_one_millisecond_to_ten_seconds(t):
    with WaitTimedRLock():
        pass
    [p] = points(t, HOLD)
    assert (p.explicit_bounds[0], p.explicit_bounds[-1]) == (0.001, 10)
    assert tuple(p.explicit_bounds) == otel.FAST_BUCKETS


def test_a_gate_records_once_by_action_at_the_hand_over_or_the_refusal(t):
    with timedlock.gate_time("call.state") as done:
        done()
        time.sleep(0.01)  # the handler: not gate time
    with pytest.raises(PermissionError):
        with timedlock.gate_time("call.verify"):
            raise PermissionError
    got = {attrs(p)["synapse.gate.action"]: p for p in points(t, GATE)}
    assert set(got) == {"call.state", "call.verify"} and all(p.count == 1 for p in got.values())
    assert got["call.state"].sum < 0.01


def test_an_unshaped_action_becomes_other(t):
    with timedlock.gate_time("call.verify; DROP"):
        pass
    [p] = points(t, GATE)
    assert attrs(p) == {"synapse.gate.action": "other"}


def test_the_pool_gauges_read_anyios_default_limiter(t, monkeypatch):
    monkeypatch.setattr(otel, "_gauges", {})

    async def register():
        timedlock.register_pool_gauges()

    anyio.run(register)
    value = lambda n: points(t, "synapse.callstate." + n)[0].value  # noqa: E731
    assert (value("threadpool.capacity"), value("threadpool.borrowed")) == (40, 0)
    assert value("threads") >= 1


def test_a_failing_commit_is_still_timed(t):
    import psycopg
    from psycopg import pq

    class Conn:
        closed = False
        info = type("I", (), {"transaction_status": pq.TransactionStatus.IDLE})()

        def execute(self, sql, params=()):
            raise psycopg.OperationalError("the server hung up")

    conn = pgconn.PgConn(Conn, threading.RLock())
    with pytest.raises(psycopg.OperationalError):
        conn.execute("COMMIT")
    [p] = points(t, "synapse.callstate.commit")
    assert p.count == 1 and not attrs(p)
    with pytest.raises(psycopg.OperationalError):
        conn.execute("SELECT 1")
    assert points(t, "synapse.callstate.commit")[0].count == 1  # only a COMMIT is timed


def test_the_audit_chain_times_its_durable_write(t, tmp_path):
    chain = make_chain(tmp_path)
    chain.open()  # writes its own start row
    [opened] = points(t, "synapse.audit.fsync")
    chain.write(event())
    [p] = points(t, "synapse.audit.fsync")
    assert p.count == opened.count + 1 and p.sum > 0 and not attrs(p)


@pytest.mark.timing
def test_the_lock_metrics_cost_microseconds_a_take(t, monkeypatch):
    def per_take(lock, n=5000):
        started = time.perf_counter()
        for _ in range(n):
            with lock:
                pass
        return (time.perf_counter() - started) / n

    on = per_take(WaitTimedRLock())
    monkeypatch.setattr(otel, "_current", None)
    off = per_take(WaitTimedRLock())
    assert on - off < 0.0005  # generous: well over 10x what it costs on a laptop; at about 100 takes/s this is under 5% of a core
