"""The flow `review` step: its validation (a person's decision is always followed by the caller's read-back), its LangGraph
shape (a waiting step whose interrupt takes only the four closed events), call-state's moves on a decision, and the same
caller journey on both flow engines."""
import asyncio
import json
import os

import pytest
from fake_llm import call
from pydantic import ValidationError

from synapse.flow import loader
from synapse.flow.validate import validate
from synapse.workers import lines, review_hold

from review_flow_fixtures import REVIEW_FLOW, review_flows
from test_callstate_staff_wiring import H, STAFF

langgraph = pytest.importorskip("langgraph")
from langgraph.types import Command  # noqa: E402

from synapse.workers.flow_graph import build, is_waiting  # noqa: E402
from seeded import CATALOGUE


def doc(text=REVIEW_FLOW):
    return loader.load_text(text, fmt="yaml")


def codes(text):
    return {i.code for i in validate(doc(text), CATALOGUE).issues}


# --- validation

def test_the_review_flow_validates_and_is_a_waiting_step():
    assert validate(doc(), CATALOGUE).ok
    assert is_waiting(doc().steps["order_review"])


@pytest.mark.parametrize("old,new,code", [
    ("approved: order_confirm", "approved: replace", "review_skips_readback"),
    ("edited: order_confirm", "edited: replace", "review_skips_readback"),
    ("rejected: replace", "rejected: order_confirm", "review_not_returning"),
    ("action: order_replacement_card\n    timeout_s: 90", "action: list_cards\n    timeout_s: 90", "review_target_wrong"),
    ("timeout_s: 90", "timeout_s: 10", "invalid"),
])
def test_a_review_that_skips_the_read_back_or_names_a_read_only_tool_is_refused(old, new, code):
    text = REVIEW_FLOW.replace(old, new, 1)
    if code == "invalid":
        with pytest.raises(Exception):
            doc(text)
        return
    assert code in codes(text)


def test_a_review_step_needs_all_four_events():
    text = REVIEW_FLOW.replace(", timeout: replace}\n  order_confirm", "}\n  order_confirm")
    assert "event_missing" in codes(text)


# --- the LangGraph shape

async def _drive(events):
    g = build(doc())
    cfg = {"configurable": {"thread_id": "t"}}
    out = await g.ainvoke({"step": "", "event": None, "seq": 0}, cfg)
    for e in events:
        out = await g.ainvoke(Command(resume=e), cfg)
    return out, (await g.aget_state(cfg)).values["step"]


def test_the_graph_waits_on_the_review_and_resumes_only_on_a_closed_event():
    out, step = asyncio.run(_drive(["handoff_lost_card", "confirm_order_replacement_card"]))
    [i] = out["__interrupt__"]
    assert step == "order_review" and i.value == {"step": "order_review", "review": True}  # ids only
    _, step = asyncio.run(_drive(["handoff_lost_card", "confirm_order_replacement_card", "approved"]))
    assert step == "order_confirm"
    _, step = asyncio.run(_drive(["handoff_lost_card", "confirm_order_replacement_card", "rejected"]))
    assert step == "replace"
    with pytest.raises(ValidationError):  # nothing is saved: the engine holds the call
        asyncio.run(_drive(["handoff_lost_card", "confirm_order_replacement_card", "yes"]))


# --- call-state's moves on a review step (no rules file: the flow alone asks for the review)

@pytest.fixture
def cs(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from synapse.callstate.app import create_app
    from test_callstate_staff_wiring import ORIGIN, Clock
    from test_reviews import Room
    monkeypatch.delenv("REVIEW_RULES_FILE", raising=False)
    f = tmp_path / "staff"
    f.write_text(STAFF + "\n")
    os.chmod(f, 0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    app = create_app(dispatcher=Room(), audit_path=str(tmp_path / "audit.jsonl"), clock=Clock(), flows_root=review_flows(tmp_path))
    return app, TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})


def _at_review(app, c):
    from test_callstate_staff_wiring import w
    from test_reviews import act
    call = c.post("/calls").json()
    call["worker_token"] = app.state.calls[call["call_id"]]["worker_token"]
    cid = call["call_id"]
    c.post(f"/calls/{cid}/caller_joined", json={"sid": "PA_first"}, headers=w(call))
    c.post(f"/calls/{cid}/verify", json={"customer_id": "C1001", "pin": "4821", "card_last4": "1111"},
           headers={"X-Keypad-Token": call["keypad_token"]})
    assert c.post(f"/calls/{cid}/handoff", json={"to": "lost_card"}, headers=w(call)).status_code == 200
    assert c.post(f"/calls/{cid}/joined", json={"agent": "lost_card"}, headers=w(call)).status_code == 200
    act(c, call, "list_cards", "")
    r = act(c, call, "request_order_card")
    assert r.status_code == 200, r.text
    return call, r.json()["review"]["id"]


def _decide(app, rid, outcome):
    from test_reviews import staff
    con = staff(app)
    [a] = con.get("/staff/approvals").json()["approvals"]
    v = con.post(f"/staff/approvals/{rid}/claim", json={"version": a["version"]}).json()["version"]
    assert con.post(f"/staff/approvals/{rid}/decide", json={"outcome": outcome, "version": v}).status_code == 200


def test_the_flow_alone_asks_for_the_review_and_the_decision_moves_the_position(cs):
    from test_reviews import act, step
    app, c = cs
    call, rid = _at_review(app, c)
    assert step(app, call) == "order_review"
    assert act(c, call, "confirm_order_card").json()["detail"] == "not in this step"  # the review step grants nothing
    _decide(app, rid, "approve")
    assert step(app, call) == "order_confirm"
    assert act(c, call, "confirm_order_card").status_code == 200
    assert act(c, call, "order_card").status_code == 200


@pytest.mark.parametrize("how", ["reject", "deadline"])
def test_a_rejection_or_a_missed_deadline_takes_the_steps_own_edge(cs, how):
    from test_callstate_staff_wiring import w
    from test_reviews import step
    app, c = cs
    call, rid = _at_review(app, c)
    if how == "reject":
        _decide(app, rid, "reject")
    else:
        with app.state.store.tx():  # a test write: inside a transaction, as on Postgres every write must be
            app.state.store.conn.execute("UPDATE hitl_reviews SET deadline = 0")
        c.get(f"/calls/{call['call_id']}/review", params={"id": rid}, headers=w(call))
    assert step(app, call) == "replace"
    trail = [t["event"] for t in app.state.calls[call["call_id"]]["flow"]["trace"]]
    assert trail[-1] == ("rejected" if how == "reject" else "timeout")


# --- the same caller journey on both engines

@pytest.mark.parametrize("engine", ["direct", "langgraph"])
def test_both_engines_hold_then_read_back_then_order_with_no_mismatch(tmp_path, monkeypatch, engine):
    from session_harness import lost_card_harness
    monkeypatch.setenv("FLOW_ENGINE", engine)
    monkeypatch.delenv("REVIEW_RULES_FILE", raising=False)
    f = tmp_path / "staff"
    f.write_text(STAFF + "\n")
    os.chmod(f, 0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    monkeypatch.setattr(review_hold, "POLL_S", 0.01)
    h = lost_card_harness(tmp_path, engine=True, flows_root=review_flows(tmp_path),
                          responses=[call("replace my debit card", "order_replacement_card", card="card-1")])
    h.run("replace my debit card")
    assert lines.review_hold() in [s.text for s in h.says]
    assert h.app.state.calls[h.call_id]["flow"]["pos"]["step"] == "order_review"

    async def approve():
        hd = {**H, "X-Staff-Id": "agent-0001", "X-Staff-Role": "agent"}
        [a] = (await h.http.get("/staff/approvals", headers=hd)).json()["approvals"]
        v = (await h.http.post(f"/staff/approvals/{a['id']}/claim", json={"version": a["version"]}, headers=hd)).json()["version"]
        assert (await h.http.post(f"/staff/approvals/{a['id']}/decide", json={"outcome": "approve", "version": v}, headers=hd)).status_code == 200
        await asyncio.sleep(0.3)
    h.runner.run(approve())
    assert lines.order_readback("debit", "1111") in [s.text for s in h.says]
    h.run("Yes please")
    assert h.app.state.bank.execute("SELECT COUNT(*) FROM card_orders").fetchone()[0] == 1
    assert h.engine.holds == 0  # the graph and call-state agreed on every move
    holds = [json.loads(l) for l in h.audit_path.read_text().splitlines() if '"flow_hold"' in l or "graph_mismatch" in l]
    assert holds == []
