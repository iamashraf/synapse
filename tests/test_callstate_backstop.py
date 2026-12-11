"""No wall clock ends a joined call, the watcher's reap and the room delete retry (fake clocks, no sleeping)."""
import asyncio
import logging

import pytest
from fastapi.testclient import TestClient

from synapse.callstate.app import _best_effort, create_app
from synapse.callstate.watcher import AgentWatcher
from test_callstate_call_limits import Clock, Dispatcher, _new, _state

ORIGIN = "http://127.0.0.1:8800"


@pytest.fixture
def env(tmp_path):
    clk = Clock()
    app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "a.jsonl"), clock=clk)
    return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}), clk


def reason(c, call):
    return c.app.state.calls[call["call_id"]].get("ended_reason")


def test_joined_call_with_its_caller_in_the_room_stays_live_after_100_hours(env):
    c, clk = env
    call = _new(c, joined=True)
    clk.t += 100 * 3600
    c.post("/calls")
    assert _state(c, call) != "ended"


def test_watcher_tick_reaps_with_no_route_hit(env):
    c, clk = env
    call = _new(c)
    clk.t += 601
    reaped = []
    w = AgentWatcher(c.app.state, None, None, None, clock=clk, reap=lambda: reaped.append(1))
    asyncio.run(w.tick())
    assert reaped
    import inspect
    assert "reap=reap" in inspect.getsource(create_app)  # wired to the real sweep
    c.app.state.watcher.lister = type("L", (), {"list": staticmethod(lambda room: asyncio.sleep(0, []))})()
    asyncio.run(c.app.state.watcher.tick())
    assert reason(c, call) == "expired"


def test_room_delete_retries_then_warns(caplog):
    n, naps = [], []
    def fn(room):
        n.append(room)
        raise RuntimeError("down")
    with caplog.at_level(logging.WARNING):
        _best_effort(fn, "r", "cid1", sleep=naps.append)
    assert len(n) == 3 and len(naps) == 2 and "cid1" in caplog.text
    n.clear()
    _best_effort(lambda r: n.append(r) or (_ for _ in ()).throw(RuntimeError()) if len(n) < 2 else None, "r", "c", sleep=lambda s: None)
    assert len(n) == 2
