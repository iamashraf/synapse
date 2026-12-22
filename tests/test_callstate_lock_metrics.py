"""Call-state's lock, gate, commit and fsync metrics: outermost-release semantics, bounded labels, 1 ms to 10 s buckets, small cost."""
import threading
import time

import anyio
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from synapse import otel
from synapse.callstate import timedlock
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
    assert w.count == 1 and attrs(w) == {"synapse.lock.site": "background"}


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
