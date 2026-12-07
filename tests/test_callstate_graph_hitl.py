"""Human-in-the-loop on a graph-engine call (FLOW_EXEC=graph, Postgres): the flow waits on a confirm and on a staff review
and resumes from the person's decision (also after a restart), the call.delta timeline names who decided, and while a
supervisor holds the call the graph neither advances nor re-runs an effect. The wider HITL suites also pass under
FLOW_EXEC=graph (see lane-b2b-report.md); this file pins what only the graph engine adds."""
import os

import pytest

pytest.importorskip("langgraph.checkpoint.postgres")

from synapse.callstate import graphexec, store as store_mod


@pytest.fixture(autouse=True)
def graph(state_db, monkeypatch):
    if os.environ.get("STORE_BACKEND") != "postgres":
        pytest.skip("the graph engine runs on Postgres only")
    monkeypatch.setenv("FLOW_EXEC", "graph")


def review_app(tmp_path, monkeypatch):
    """test_review_step's call-state on the review flow (no rules file: the flow alone asks for the review)."""
    from fastapi.testclient import TestClient
    from review_flow_fixtures import review_flows
    from synapse.callstate.app import create_app
    from test_callstate_staff_wiring import ORIGIN, STAFF, Clock
    from test_reviews import Room
    monkeypatch.delenv("REVIEW_RULES_FILE", raising=False)
    f = tmp_path / "staff"
    f.write_text(STAFF + "\n")
    os.chmod(f, 0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    app = create_app(dispatcher=Room(), audit_path=str(tmp_path / "audit.jsonl"), clock=Clock(), flows_root=review_flows(tmp_path))
    return app, TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})


def timeline(app, cid):
    return graphexec.timeline(app.state.store.conn, cid)


def test_a_staff_review_is_waited_on_resumed_after_a_restart_and_the_timeline_names_the_person(tmp_path, monkeypatch):
    from test_review_step import _at_review, _decide
    from test_reviews import act, step
    app, c = review_app(tmp_path, monkeypatch)
    call, rid = _at_review(app, c)
    cid = call["call_id"]
    assert app.state.calls[cid]["flow"]["exec"] == "graph" and step(app, call) == "order_review"
    assert act(c, call, "confirm_order_card").json()["detail"] == "not in this step"  # the graph waits: nothing passes it
    assert timeline(app, cid)[-1]["node"] == "order_review__wait" and timeline(app, cid)[-1]["status"] == "waiting"
    store_mod.close_all()  # restart while the person has not decided
    app, c = review_app(tmp_path, monkeypatch)
    assert step(app, call) == "order_review"
    _decide(app, rid, "approve")
    assert step(app, call) == "order_confirm"
    decided = [t for t in timeline(app, cid) if t["node"] == "order_review__wait" and t["status"] == "done"]
    assert decided and decided[-1]["by"] == {"kind": "staff", "who": "ann"} and decided[-1]["event"] == "approved"
    assert act(c, call, "confirm_order_card").status_code == 200  # the caller's yes: a confirm the graph waited on
    assert step(app, call) != "order_confirm"
    assert "__resync__" not in [t["node"] for t in timeline(app, cid)]


def test_while_a_supervisor_holds_the_call_the_graph_neither_moves_nor_reruns_an_effect(tmp_path, monkeypatch):
    from test_hitl_takeover import hand_back, take
    from test_callstate_staff_wiring import w
    from test_reviews import act, at_replace, make, step
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    monkeypatch.setenv("LIVEKIT_WS_URL", "ws://lk.test:7880")
    app, c = make(tmp_path, monkeypatch, rules=None)
    call = at_replace(app, c)
    cid = call["call_id"]
    assert act(c, call, "request_order_card").status_code == 200
    r = take(app, cid)
    assert r.status_code == 200, r.text
    held_at, rows = step(app, call), len(timeline(app, cid))
    for name in ("request_order_card", "confirm_order_card", "order_card"):
        assert act(c, call, name).json()["detail"] == "person on call"
    assert c.post(f"/calls/{cid}/handoff", json={"to": "front_door"}, headers=w(call)).json()["detail"] == "person on call"
    assert (step(app, call), len(timeline(app, cid))) == (held_at, rows)  # no node ran while the person held the call
    assert app.state.bank.execute("SELECT COUNT(*) FROM card_orders").fetchone()[0] == 0
    app.state.escalation.media_ok(cid)
    eid = app.state.escalation.store.open_escalation_of(cid).eid
    assert hand_back(app, r.json()["eid"] if "eid" in r.json() else eid).status_code == 200
    assert act(c, call, "request_order_card").status_code == 200  # the assistant acts again, through the graph
    after = timeline(app, cid)[rows:]
    assert after and all(t["node"] != "__init__" for t in after)  # the same thread goes on: no effect re-ran from the start
