import json

import pytest
from fastapi.testclient import TestClient

from synapse.callstate.app import create_app
from synapse.callstate.limits import InMemoryCallLimiter

ORIGIN = "http://127.0.0.1:8800"


class Dispatcher:
    def dispatch(self, agent_name, room, metadata):
        pass


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def env(tmp_path):
    clk = Clock()
    app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "audit.jsonl"), clock=clk)
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    return c, clk, tmp_path / "audit.jsonl"


def _new(c, joined=False):
    call = c.post("/calls").json()
    call["worker_token"] = c.app.state.calls[call["call_id"]]["worker_token"]
    if joined:
        r = c.post(f"/calls/{call['call_id']}/caller_joined", json={"sid": "PA_first"}, headers=_w(call))
        assert r.status_code == 200
    return call


def _w(call):
    return {"Authorization": f"Bearer {call['worker_token']}", "X-Caller-Sid": "PA_first"}


def _state(c, call):
    return c.get(f"/calls/{call['call_id']}/state", headers=_w(call)).json()["state"]


def _expired_rows(audit, call):
    rows = [json.loads(x) for x in audit.read_text().splitlines()]
    return [r for r in rows if r["call_id"] == call["call_id"] and r["action"] == "expired"]


def test_unjoined_call_past_the_token_life_is_ended_expired(env):
    c, clk, audit = env
    call = _new(c)
    clk.t += 601  # CALL_TOKEN_TTL default 600
    c.post("/calls")  # any create reaps
    assert c.app.state.calls[call["call_id"]]["state"] == "ended"  # never joined, so no sid to read it with
    assert len(_expired_rows(audit, call)) == 1


def test_joined_call_past_the_30_minute_limit_is_ended_expired(env):
    c, clk, audit = env
    call = _new(c, joined=True)
    clk.t += 1801  # CALL_MAX_SECONDS default 1800
    c.post("/calls")  # any create reaps
    assert _state(c, call) == "ended"
    assert len(_expired_rows(audit, call)) == 1
    c.post("/calls")  # a second reap adds no second row
    assert len(_expired_rows(audit, call)) == 1


def test_joined_call_is_lapsed_once_at_max_seconds_and_its_slot_is_freed():
    lim = InMemoryCallLimiter(10, 60.0, 100, 1800.0, 100, 100, token_ttl=600.0)
    lim.admit("a", 0.0, "joined")
    lim.mark_joined("joined")
    assert lim.take_lapsed(1799.0) == [] and "joined" in lim._live
    assert lim.take_lapsed(1800.0) == ["joined"] and "joined" not in lim._live
    assert lim.take_lapsed(1801.0) == []
