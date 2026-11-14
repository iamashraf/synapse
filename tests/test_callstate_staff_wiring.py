"""The staff helpers wired into the real call-state app: call fields, events, Ctx, routes, policy (build group C)."""
import json
import logging
import os
import sqlite3

import pytest
from fastapi.testclient import TestClient

from synapse.callstate.app import create_app

ORIGIN = "http://127.0.0.1:8800"
STAFF = "stAffT0kenZ9xQ2mLpV7sWd4Yc8Zr1AbCdE"
TP_ID = "0af7651916cd43dd8448eb211c80319c"
TP = f"00-{TP_ID}-b7ad6b7169203331-01"


class Dispatcher:
    def dispatch(self, agent_name, room, metadata):
        pass


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def build(tmp_path, monkeypatch, staff=True, provider=None, **kw):
    if staff:
        f = tmp_path / "staff"
        f.write_text(STAFF + "\n")
        os.chmod(f, 0o600)
        monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    else:
        monkeypatch.delenv("STAFF_TOKEN_FILE", raising=False)
    clk = Clock()
    app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "audit.jsonl"), clock=clk,
                     tracer_provider=provider, **kw)
    return app, TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}), clk


def new(c, app, **headers):
    call = c.post("/calls", headers=headers).json()
    call["worker_token"] = app.state.calls[call["call_id"]]["worker_token"]
    return call


def w(call):
    return {"Authorization": f"Bearer {call['worker_token']}"}


# task 1: call fields

def test_a_new_call_has_the_staff_fields(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    call = app.state.calls[new(c, app)["call_id"]]
    assert call["transcript"] == [] and call["ended_reason"] is None and call["ended_at"] is None
    assert call["trace_id"] is None  # no tracer provider: no span


def test_trace_id_is_the_requests_32_hex_trace_when_a_traceparent_is_sent(tmp_path, monkeypatch, mem):
    provider, _ = mem
    app, c, _ = build(tmp_path, monkeypatch, provider=provider)
    call = new(c, app, traceparent=TP, Authorization="Bearer x")
    assert app.state.calls[call["call_id"]]["trace_id"] == TP_ID
    stored = sqlite3.connect(tmp_path / "state.db").execute("SELECT trace_id FROM calls").fetchone()[0]
    assert stored == TP_ID


@pytest.mark.parametrize("how,reason", [("keypad", "hangup"), ("worker_end", "closed"), ("closed", "closed")])
def test_each_ending_path_sets_ended_reason_and_time(tmp_path, monkeypatch, how, reason):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    cid = call["call_id"]
    if how == "keypad":
        assert c.post(f"/calls/{cid}/end", headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    elif how == "worker_end":
        assert c.post(f"/calls/{cid}/end", headers=w(call)).status_code == 200
    else:
        assert c.post(f"/calls/{cid}/closed", headers=w(call)).status_code == 200
    got = app.state.calls[cid]
    assert got["state"] == "ended" and got["ended_reason"] == reason and got["ended_at"] > 0


def test_a_lapsed_call_ends_as_expired(tmp_path, monkeypatch):
    app, c, clk = build(tmp_path, monkeypatch)
    cid = new(c, app)["call_id"]
    clk.t += 100_000  # past the room token's life with nobody joined
    c.post("/calls")  # reap runs on the next call
    assert app.state.calls[cid]["ended_reason"] == "expired"


# task 2: events written inside mutate

def events(app):
    return app.state.store.events_after(0, 1000)[0]


def flow_app(tmp_path, monkeypatch, **kw):
    from flow_registry_fixtures import v002_flows
    return build(tmp_path, monkeypatch, flows_root=v002_flows(tmp_path), **kw)


def go_lost_card(c, call):
    assert c.post(f"/calls/{call['call_id']}/handoff", json={"to": "lost_card"}, headers=w(call)).status_code == 200
    assert c.post(f"/calls/{call['call_id']}/joined", json={"agent": "lost_card"}, headers=w(call)).status_code == 200


def test_events_for_start_a_move_and_the_end(tmp_path, monkeypatch, mem):
    provider, _ = mem
    app, c, _ = flow_app(tmp_path, monkeypatch, provider=provider)
    call = new(c, app, traceparent=TP, Authorization="Bearer x")
    go_lost_card(c, call)
    c.post(f"/calls/{call['call_id']}/end", headers={"X-Keypad-Token": call["keypad_token"]})
    rows = events(app)
    assert [r["kind"] for r in rows] == ["call.started", "call.step", "call.ended"]
    assert rows[0]["data"].keys() == {"line", "flow", "version"}
    assert rows[1]["data"]["event"] == "handoff_lost_card" and rows[1]["data"]["step"]
    assert rows[2]["data"] == {"reason": "hangup"}
    assert {r["call_id"] for r in rows} == {call["call_id"]} and {r["trace_id"] for r in rows} == {TP_ID}
    assert all(r["at"].endswith("Z") and len(r["at"]) == 20 for r in rows)  # RFC 3339 UTC, seconds


def test_a_rolled_back_mutate_writes_no_events(tmp_path, monkeypatch):
    app, c, _ = flow_app(tmp_path, monkeypatch)
    call = new(c, app)
    before = len(events(app))
    real = app.state.store.save_call

    def save_then_fail(call_):
        real(call_)
        raise sqlite3.OperationalError("disk")
    app.state.store.save_call = save_then_fail
    assert c.post(f"/calls/{call['call_id']}/closed", headers=w(call)).status_code == 503
    app.state.store.save_call = real
    assert len(events(app)) == before and app.state.calls[call["call_id"]]["state"] != "ended"
