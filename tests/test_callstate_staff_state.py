"""GET /staff/calls/{id}/state: the read-only staff view of one call, on the real app (build group F)."""
import json
import os

import pytest
from fastapi.testclient import TestClient

from flow_registry_fixtures import v002_flows
from synapse.callstate.app import create_app

ORIGIN = "http://127.0.0.1:8800"
STAFF = "stAffT0kenZ9xQ2mLpV7sWd4Yc8Zr1AbCdE"
H = {"X-Staff-Token": STAFF}
KEYS = {"id", "state", "tier", "active_agent", "hops", "customer_verified", "caller_joined", "pending_action",
        "handoff_pending", "flow", "trace_id", "ended_reason", "ended_at"}
FLOW_KEYS = {"line", "flow", "version", "sha256", "step", "type", "deadline_in", "turns", "seq"}


class Dispatcher:
    def dispatch(self, agent_name, room, metadata):
        pass


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def build(tmp_path, monkeypatch, staff=True):
    if staff:
        f = tmp_path / "staff"
        f.write_text(STAFF + "\n")
        os.chmod(f, 0o600)
        monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    else:
        monkeypatch.delenv("STAFF_TOKEN_FILE", raising=False)
    app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "audit.jsonl"), clock=Clock(),
                     state_db=str(tmp_path / "state.db"), flows_root=v002_flows(tmp_path))
    return app, TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})


def new(c, app, verify=True):
    call = c.post("/calls").json()
    call["worker_token"] = app.state.calls[call["call_id"]]["worker_token"]
    if verify:
        c.post(f"/calls/{call['call_id']}/caller_joined", json={"sid": "PA_first"}, headers=w(call))
        r = c.post(f"/calls/{call['call_id']}/verify", json={"customer_id": "C1001", "pin": "4821", "card_last4": "1111"},
                   headers={"X-Keypad-Token": call["keypad_token"]})
        assert r.status_code == 200
    return call


def w(call):
    return {"Authorization": f"Bearer {call['worker_token']}", "X-Caller-Sid": "PA_first"}


def post(c, call, tail, body=None):
    r = c.post(f"/calls/{call['call_id']}{tail}", json=body, headers=w(call))
    assert r.status_code == 200, r.text
    return r


def state(c, call):
    return c.get(f"/staff/calls/{call['call_id']}/state", headers=H)


def snapshot(app, tmp_path):
    return (json.dumps([app.state.store.load_calls(), app.state.store.load_ended()], default=repr, sort_keys=True),
            len((tmp_path / "audit.jsonl").read_text().splitlines()) if (tmp_path / "audit.jsonl").exists() else 0)


def test_a_live_call_at_the_front_step(tmp_path, monkeypatch):
    app, c = build(tmp_path, monkeypatch)
    call = new(c, app)
    got = state(c, call).json()
    assert got.keys() == KEYS and got["flow"].keys() == FLOW_KEYS
    assert (got["id"], got["state"], got["tier"], got["active_agent"], got["hops"]) == (
        call["call_id"], "live", "strong_verified", "front_door", 0)
    assert (got["customer_verified"], got["caller_joined"], got["pending_action"], got["handoff_pending"]) == (
        True, True, None, False)  # caller_joined: verifying needs the join, which `new` posts
    assert got["flow"]["step"] == "front" and (got["ended_reason"], got["ended_at"]) == (None, None)


def test_after_a_handoff_request_and_after_the_move(tmp_path, monkeypatch):
    app, c = build(tmp_path, monkeypatch)
    call = new(c, app, verify=False)
    assert state(c, call).json()["customer_verified"] is False
    call = new(c, app)
    post(c, call, "/caller_joined", {"sid": "PA_first"})
    post(c, call, "/handoff", {"to": "lost_card"})
    mid = state(c, call).json()
    assert (mid["handoff_pending"], mid["hops"], mid["active_agent"], mid["caller_joined"]) == (True, 1, "front_door", True)
    post(c, call, "/joined", {"agent": "lost_card"})
    got = state(c, call).json()
    assert (got["handoff_pending"], got["active_agent"], got["flow"]["step"], got["flow"]["seq"]) == (False, "lost_card", "lost_card", 1)


def test_a_pending_freeze_is_named_but_no_card_is_shown(tmp_path, monkeypatch):
    app, c = build(tmp_path, monkeypatch)
    call = new(c, app)
    post(c, call, "/handoff", {"to": "lost_card"})
    post(c, call, "/joined", {"agent": "lost_card"})
    post(c, call, "/action/list_cards", {"card": ""})
    post(c, call, "/action/request_freeze", {"card": "card-1"})
    r = state(c, call)
    assert r.json()["pending_action"] == "freeze_confirmation" and r.json()["flow"]["step"] == "freeze_confirm"
    for secret in ("card-1", "CARD-1001-A", "CARD-1001-B", "1111", "debit"):
        assert secret not in r.text


def test_nothing_secret_is_in_the_body(tmp_path, monkeypatch):
    app, c = build(tmp_path, monkeypatch)
    call = new(c, app)
    stored = app.state.calls[call["call_id"]]
    stored["record"].facts["note"] = "FACT-SECRET-TEXT"
    stored["record"].intent = "INTENT-SECRET-TEXT"
    body = state(c, call).text
    for secret in (STAFF, call["worker_token"], call["keypad_token"], stored["worker_hash"], stored["keypad_hash"],
                   "C1001", "4821", stored["room"], "FACT-SECRET-TEXT", "INTENT-SECRET-TEXT"):
        assert secret not in body
    assert '"body"' not in body


def test_reading_changes_nothing_stored_and_adds_no_audit_row(tmp_path, monkeypatch):
    app, c = build(tmp_path, monkeypatch)
    call = new(c, app)
    post(c, call, "/handoff", {"to": "lost_card"})
    before = snapshot(app, tmp_path)
    for _ in range(3):
        assert state(c, call).status_code == 200
    assert snapshot(app, tmp_path) == before
    assert c.get(f"/staff/calls/{call['call_id']}/state", headers={"X-Staff-Token": "wrong"}).status_code == 403
    rows_after = snapshot(app, tmp_path)
    assert rows_after[0] == before[0] and rows_after[1] - before[1] <= 1  # only the folded refusal row


def test_an_ended_call_after_a_restart(tmp_path, monkeypatch):
    app, c = build(tmp_path, monkeypatch)
    call = new(c, app)
    post(c, call, "/closed")
    app2, c2 = build(tmp_path, monkeypatch)
    got = state(c2, call).json()
    assert got.keys() == KEYS and got["state"] == "ended" and got["ended_reason"] == "closed"
    assert got["ended_at"].endswith("Z") and len(got["ended_at"]) == 20


@pytest.mark.parametrize("hdr", [None, "", "wrong", STAFF[:-1]])
def test_wrong_or_absent_token_403(tmp_path, monkeypatch, hdr):
    app, c = build(tmp_path, monkeypatch)
    call = new(c, app)
    r = c.get(f"/staff/calls/{call['call_id']}/state", headers={} if hdr is None else {"X-Staff-Token": hdr})
    assert r.status_code == 403 and r.json() == {"detail": "forbidden"}


def test_worker_and_keypad_tokens_403(tmp_path, monkeypatch):
    app, c = build(tmp_path, monkeypatch)
    call = new(c, app)
    for tok in (call["worker_token"], call["keypad_token"]):
        assert c.get(f"/staff/calls/{call['call_id']}/state", headers={"X-Staff-Token": tok}).status_code == 403


def test_no_token_file_503(tmp_path, monkeypatch):
    app, c = build(tmp_path, monkeypatch, staff=False)
    r = c.get("/staff/calls/x/state", headers=H)
    assert r.status_code == 503 and r.json() == {"detail": "staff access unavailable"}


def test_unknown_id_404_same_body_as_the_detail_route(tmp_path, monkeypatch):
    app, c = build(tmp_path, monkeypatch)
    a, b = c.get("/staff/calls/" + "0" * 32 + "/state", headers=H), c.get("/staff/calls/" + "0" * 32, headers=H)
    assert a.status_code == 404 and a.json() == b.json()


def test_a_hand_written_ended_reason_reads_as_null_after_a_restart(tmp_path, monkeypatch):
    import sqlite3
    app, c = build(tmp_path, monkeypatch)
    call = new(c, app)
    post(c, call, "/closed")
    sqlite3.connect(tmp_path / "state.db").execute("UPDATE calls SET ended_reason='PIN 4821'").connection.commit()
    app2, c2 = build(tmp_path, monkeypatch)
    cid = call["call_id"]
    d, s = c2.get(f"/staff/calls/{cid}", headers=H), state(c2, call)
    assert d.json()["ended_reason"] is None and s.json()["ended_reason"] is None
    assert "4821" not in d.text + s.text and s.json()["state"] == "ended"
