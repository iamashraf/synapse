"""One trace per call: every request for a call joins the trace of its creation request."""
import json
import sqlite3

import pytest

from synapse.callstate.store import Store
from fastapi.testclient import TestClient

from synapse.callstate.app import create_app
from tests.test_callstate_staff_wiring import ORIGIN, STAFF

FORGED = "0af7651916cd43dd8448eb211c80319c"
FORGED_TP = f"00-{FORGED}-b7ad6b7169203331-01"


class Capture:
    def __init__(self):
        self.metas = []

    def dispatch(self, agent_name, room, metadata):
        self.metas.append(json.loads(metadata))


@pytest.fixture
def env(tmp_path, monkeypatch, mem):
    provider, exp = mem
    cap = Capture()
    f = tmp_path / "staff"
    f.write_text(STAFF + "\n")
    f.chmod(0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    app = create_app(dispatcher=cap, audit_path=str(tmp_path / "audit.jsonl"), tracer_provider=provider)
    return app, TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}), exp, cap


def test_every_request_of_a_call_shares_its_creation_trace(env):
    app, c, exp, cap = env
    call = c.post("/calls").json()
    cid, call_obj = call["call_id"], app.state.calls[call["call_id"]]
    tid, sid = call_obj["trace_id"], call_obj["trace_span"]
    assert len(tid) == 32 and len(sid) == 16
    wk = {"Authorization": f"Bearer {call_obj['worker_token']}"}
    assert c.post(f"/calls/{cid}/transcript", json={"who": "caller", "text": "hi", "seq": 0}, headers=wk).status_code == 204
    assert c.get(f"/staff/calls/{cid}", headers={"X-Staff-Token": STAFF}).json()["trace_id"] == tid
    assert c.post(f"/calls/{cid}/end", headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    assert c.post(f"/calls/{cid}/closed", headers=wk).status_code == 200
    spans = exp.get_finished_spans()
    assert len(spans) == 5 and {format(s.context.trace_id, "032x") for s in spans} == {tid}
    for s in spans:
        if "end" in s.name or "closed" in s.name or "transcript" in s.name or "staff" in s.name:
            assert format(s.parent.span_id, "016x") == sid
    roots = [s for s in spans if s.parent is None]
    assert [s.name for s in roots] == ["callstate POST /calls"] and format(roots[0].context.span_id, "016x") == sid


def test_dispatch_metadata_carries_the_call_trace(env):
    app, c, _, cap = env
    cid = c.post("/calls").json()["call_id"]
    call = app.state.calls[cid]
    assert cap.metas[0]["traceparent"] == f"00-{call['trace_id']}-{call['trace_span']}-01"
    assert set(cap.metas[0]) == {"call_id", "worker_token", "traceparent"}


def test_own_traceparent_with_bearer_still_continues(env):
    app, c, exp, _ = env
    call = c.post("/calls").json()
    wk = app.state.calls[call["call_id"]]["worker_token"]
    c.post(f"/calls/{call['call_id']}/transcript", json={"who": "caller", "text": "hi", "seq": 0},
           headers={"Authorization": f"Bearer {wk}", "traceparent": FORGED_TP})
    s = [s for s in exp.get_finished_spans() if "transcript" in s.name][0]
    assert format(s.context.trace_id, "032x") == FORGED


def test_forged_traceparent_without_bearer_is_ignored(env):
    app, c, exp, _ = env
    call = c.post("/calls").json()
    c.post(f"/calls/{call['call_id']}/end", headers={"X-Keypad-Token": call["keypad_token"], "traceparent": FORGED_TP})
    s = [s for s in exp.get_finished_spans() if s.name.endswith("/end")][0]
    assert format(s.context.trace_id, "032x") == app.state.calls[call["call_id"]]["trace_id"] != FORGED


def test_unknown_call_gets_a_fresh_root(env):
    _, c, exp, _ = env
    c.post(f"/calls/{'a' * 32}/end")
    s = exp.get_finished_spans()[0]
    assert s.parent is None


def test_span_id_survives_a_restart(tmp_path):
    db = str(tmp_path / "s.db")
    s = Store(db)
    from tests.test_callstate_ended import call
    s.save_call(call("c1") | {"trace_id": "a" * 32, "trace_span": "b" * 16})
    assert Store(db).load_calls()["c1"]["trace_span"] == "b" * 16


def test_old_schema_gains_trace_span(tmp_path):
    db = tmp_path / "old.db"
    old = sqlite3.connect(db)
    old.execute("CREATE TABLE calls(id TEXT PRIMARY KEY, room TEXT, state TEXT, customer_id TEXT, keypad_hash TEXT, "
                "worker_hash TEXT, record TEXT, pending TEXT, pending_handoff TEXT, dispatches INT, agent_seen INT, "
                "caller_seen INT, created_at REAL, flow TEXT, transcript TEXT NOT NULL DEFAULT '[]', trace_id TEXT, "
                "ended_reason TEXT, ended_at REAL)")
    old.commit()
    old.close()
    s = Store(str(db))
    assert [r[1] for r in s.conn.execute("PRAGMA table_info(calls)")].count("trace_span") == 1
