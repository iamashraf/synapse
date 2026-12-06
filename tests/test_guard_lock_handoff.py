"""Gap 5: a guard-locked call can still hand off, escalate and end, and still cannot call bank, memory or connector tools."""
from test_callstate_store import action, client, make_app, mk, to_lost_card, worker

from tests.test_flow_person_line import ask, flows_with_person_line, new_call
from tests.test_guard_lock import flag
from tests.test_staff_escalation import World


def test_a_locked_call_hands_off_with_no_call_locked_reason_and_stays_locked(tmp_path):
    a = make_app(tmp_path)
    call = mk(a)
    to_lost_card(a, call)
    assert flag(a, call).status_code == 204
    r = client(a).post(f"/calls/{call['call_id']}/handoff", json={"to": "front_door"}, headers=worker(call))
    assert r.status_code == 200 and r.json() == {"allowed": True}
    assert client(a).post(f"/calls/{call['call_id']}/joined", json={"agent": "front_door"}, headers=worker(call)).status_code == 200
    assert a.state.calls[call["call_id"]]["guard_locked"] is True
    r = action(a, call, "list_cards", "")
    assert r.status_code == 403 and r.json()["detail"] == "call locked"  # the hand-off released nothing


def test_a_locked_call_still_ends(tmp_path):
    a = make_app(tmp_path)
    call = mk(a)
    to_lost_card(a, call)
    assert flag(a, call).status_code == 204
    assert client(a).post(f"/calls/{call['call_id']}/end", headers=worker(call)).status_code in (200, 204)


def test_a_locked_call_can_escalate_and_cancel_and_stays_locked(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, flows_root=flows_with_person_line(tmp_path))
    w.ready()
    cid, h = new_call(w)
    h["X-Caller-Sid"] = "PA_first"
    assert w.c.post(f"/calls/{cid}/caller_joined", json={"sid": "PA_first"}, headers=h).status_code == 200
    assert w.c.post(f"/calls/{cid}/guard_flag", headers=h).status_code == 204
    r = ask(w, cid, h)
    assert r.status_code == 200 and r.json()["mode"] == "waiting"
    assert w.c.post(f"/calls/{cid}/escalation/cancel", headers=h, json={}).status_code == 200
    assert w.app.state.calls[cid]["guard_locked"] is True
    r = w.c.post(f"/calls/{cid}/action/connector_call", json={"tool": "x", "need": "", "req": "0" * 32}, headers=h)
    assert r.status_code == 403  # refused (this caller is also unverified, so the tier reason comes first)
