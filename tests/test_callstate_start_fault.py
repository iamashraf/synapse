"""A line that cannot run at start still reaches a person: call-state stores a call with no flow and the start fault, and
the escalation the worker raises at once (start_fault_handoff: ai_flag, cannot_help) is accepted and queued for that
flowless, unverified call."""
from graph_flows import graph_flows
from test_staff_escalation import World


def test_a_start_fault_call_is_queued_for_a_person_when_the_worker_escalates(tmp_path, monkeypatch):
    monkeypatch.delenv("FLOW_EXEC", raising=False)  # a graph-only line with the engine off: the start fault
    w = World(tmp_path, monkeypatch, flows_root=graph_flows(tmp_path / "f"))
    r = w.c.post("/calls", json={"line": "graph"})
    assert r.status_code == 200, r.text
    cid = r.json()["call_id"]
    call = w.app.state.calls[cid]
    assert call["flow"] is None and call["start_fault"] is True
    auth = {"Authorization": f"Bearer {call['worker_token']}", "X-Caller-Sid": "PA_first"}
    assert w.c.post(f"/calls/{cid}/caller_joined", json={"sid": "PA_first"}, headers=auth).status_code == 200
    w.ready()  # a person signed in: with nobody the escalation is unstaffed and the call stays with the AI
    r = w.c.post(f"/calls/{cid}/escalate", json={"trigger": "ai_flag", "reason": "cannot_help", "attachment": None}, headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["mode"] == "waiting"
    esc = w.app.state.escalation.store.open_escalation_of(cid)
    assert esc is not None and esc.state == "queued"
