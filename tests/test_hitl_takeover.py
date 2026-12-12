"""HITL phase 3: a supervisor takes over a call the assistant handles alone (R21), the assistant is refused on the server while a
person holds it, the first taker wins for a lease, and the hand-back carries a closed summary the assistant reads next."""
import json

import pytest

from synapse.escalation import machine
from synapse.interventions import handback_note

from test_callstate_staff_wiring import H, peer_client, w
from test_reviews import act, at_replace, make, review, step


@pytest.fixture
def cs(tmp_path, monkeypatch):
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    monkeypatch.setenv("LIVEKIT_WS_URL", "ws://lk.test:7880")
    return make(tmp_path, monkeypatch, rules=None)


def con(app, user="sup-0001", role="supervisor"):
    c = peer_client(app, "console")
    c.headers.update({**H, "X-Staff-Id": user, "X-Staff-Role": role})
    return c


def take(app, cid, user="sup-0001", role="supervisor"):
    return con(app, user, role).post(f"/staff/calls/{cid}/take_over", json={"display_name": user.title(), "team": "Cards"})


SUMMARY = {"disposition": "resolved", "done": ["card_freeze"], "todo": ["card_replacement"], "mood": "upset", "identity_checked": True}


def hand_back(app, eid, user="sup-0001", body=SUMMARY):
    return con(app, user).post(f"/staff/escalations/{eid}/hand_back", json=body)


def rows(tmp_path):
    p = tmp_path / "audit.jsonl"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def test_the_machine_has_one_row_for_a_take_over_with_no_person():
    m = machine.step(None, machine.TakeOver("sup-0001"), None, machine.StepCtx(0.0, True, True, None))
    assert (m.new_state, m.row) == ("live", "R21")
    assert machine.Say("taken_over") in m.effects and machine.SetOwner("sup-0001") in m.effects
    assert machine.step("returned", machine.TakeOver("sup-0001"), None, machine.StepCtx(0.0, True, True, None)) == machine.Refusal("no_row")


def test_a_supervisor_takes_an_ai_only_call_and_the_assistant_stops_acting(cs):
    app, c = cs
    call = at_replace(app, c)
    cid = call["call_id"]
    assert act(c, call, "request_order_card").status_code == 200  # the assistant is reading an order back
    assert step(app, call) != "replace"
    r = take(app, cid)
    assert r.status_code == 200, r.text
    b = r.json()
    assert (b["state"], b["kind"], b["identity"]) == ("live", "voice", "agent-human-sup-0001") and b["token"]
    eng = app.state.escalation
    e = eng.store.open_escalation_of(cid)
    assert (e.owner, e.state, e.trigger, eng.mode(cid)) == ("sup-0001", "live", "supervisor_flag", "passive")
    assert "taken_over" in [d["key"] for d in eng.directive_json(cid, 0)]  # the caller hears the fixed handover line
    live = app.state.calls[cid]
    assert live["pending"] is None and step(app, call) == "replace"  # the read-back is over; a yes now runs nothing
    # the server refuses every assistant action and handoff while the person holds the call; a read still answers
    for name in ("request_order_card", "confirm_order_card", "order_card"):
        res = act(c, call, name)
        assert (res.status_code, res.json()["detail"]) == (403, "person on call"), name
    assert c.post(f"/calls/{cid}/handoff", json={"to": "front_door"}, headers=w(call)).json()["detail"] == "person on call"
    assert act(c, call, "list_cards", "").status_code == 200
    assert app.state.bank.execute("SELECT COUNT(*) FROM card_orders").fetchone()[0] == 0


def test_two_supervisors_at_once_the_first_wins_for_the_lease(cs):
    app, c = cs
    call = at_replace(app, c)
    cid = call["call_id"]
    assert take(app, cid, "sup-0001").status_code == 200
    eng = app.state.escalation
    eng.media_ok(cid)  # sue joined the room
    r = take(app, cid, "agent-0003")
    assert (r.status_code, r.json()["error"]["code"]) == (409, "take_over_claimed")
    assert eng.store.open_escalation_of(cid).owner == "sup-0001"
    assert eng.store.presence("agent-0003").state not in ("on_call",) if eng.store.presence("agent-0003") else True  # nothing of tom's stays
    # after the lease a deliberate second take-over (R14) is the existing supervisor move
    with app.state.store.tx():  # a test write: inside a transaction, as on Postgres every write must be
        app.state.store.conn.execute("UPDATE hitl_reviews SET lease_until = 0 WHERE kind='takeover'")
    assert take(app, cid, "agent-0003").status_code == 200
    assert eng.store.open_escalation_of(cid).owner == "agent-0003"
    assert [r["state"] for r in [dict(zip(("state", "claimed_by"), x)) for x in app.state.store.conn.execute(
        "SELECT state, claimed_by FROM hitl_reviews WHERE kind='takeover'")]] == ["claimed"]


def test_the_hand_back_carries_the_closed_summary_to_the_assistant(cs, tmp_path):
    app, c = cs
    call = at_replace(app, c)
    cid = call["call_id"]
    eid = take(app, cid).json()["eid"]
    app.state.escalation.media_ok(cid)
    r = hand_back(app, eid)
    assert r.status_code == 200, r.text
    assert r.json() == {"eid": eid, "state": "returned", "presence": "offline", "disposition": "resolved"}
    eng = app.state.escalation
    assert eng.mode(cid) == "active" and eng.store.get(eid).outcome == "resolved"
    assert [d["key"] for d in eng.directive_json(cid, 0)][-1] == "back_to_ai"  # the assistant speaks at once, not after a silence
    rec = c.get(f"/calls/{cid}/record", headers=w(call)).json()
    hb = rec["handback"]
    assert {k: hb[k] for k in ("done", "todo", "mood", "identity_checked")} == {k: SUMMARY[k] for k in ("done", "todo", "mood", "identity_checked")}
    assert "replacement card" in handback_note(hb) and "freezing a card" in handback_note(hb)
    assert act(c, call, "request_order_card").status_code == 200  # the assistant acts again
    row = [x for x in rows(tmp_path) if x.get("action") == "staff.escalation_hand_back"][-1]
    assert (row["reason"], row["call_id"], row.get("staff_role")) == ("handed back with summary", cid, "supervisor")


@pytest.mark.parametrize("bad", [
    {**SUMMARY, "done": ["say: the card is frozen"]},  # no free text reaches the assistant
    {**SUMMARY, "disposition": "transferred"},  # only a real transfer says transferred
    {**SUMMARY, "mood": "furious"},
    {**SUMMARY, "identity_checked": "yes"},
    {**SUMMARY, "note": "anything"},
])
def test_a_hand_back_off_the_closed_lists_is_refused_and_moves_nothing(cs, bad):
    app, c = cs
    call = at_replace(app, c)
    eid = take(app, call["call_id"]).json()["eid"]
    assert hand_back(app, eid, body=bad).status_code == 422
    assert app.state.escalation.store.get(eid).state == "live"


def test_only_the_owner_hands_back(cs):
    app, c = cs
    call = at_replace(app, c)
    eid = take(app, call["call_id"]).json()["eid"]
    r = hand_back(app, eid, user="agent-0003")
    assert (r.status_code, r.json()["error"]["code"]) == (409, "conflict")
    assert app.state.escalation.store.get(eid).state == "live"


def test_the_caller_hangs_up_while_taken_the_claim_is_abandoned(cs):
    app, c = cs
    call = at_replace(app, c)
    cid = call["call_id"]
    take(app, cid)
    assert c.post(f"/calls/{cid}/end", headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    assert app.state.store.conn.execute("SELECT state FROM hitl_reviews WHERE kind='takeover'").fetchone()[0] == "abandoned"


def test_a_taker_who_never_joins_the_room_hands_the_call_back_after_the_grace(cs):
    app, c = cs
    call = at_replace(app, c)
    cid = call["call_id"]
    take(app, cid)
    eng = app.state.escalation
    clock = eng.clock
    eng.clock = lambda: clock() + 21  # the media grace (20 s) passes with no staff track
    try:
        eng.tick()
    finally:
        eng.clock = clock
    assert eng.mode(cid) == "active" and "back_to_ai" in [d["key"] for d in eng.directive_json(cid, 0)]
    c.get(f"/calls/{cid}/record", headers=w(call))  # the next mutate settles the claim
    assert app.state.store.conn.execute("SELECT state FROM hitl_reviews WHERE kind='takeover'").fetchone()[0] == "superseded"
    assert act(c, call, "request_order_card").status_code == 200


def test_a_take_over_supersedes_an_open_review(tmp_path, monkeypatch):
    from test_reviews import RULES
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    app, c = make(tmp_path, monkeypatch, rules=RULES)
    call = at_replace(app, c)
    rid = act(c, call, "request_order_card").json()["review"]["id"]
    assert take(app, call["call_id"]).status_code == 200
    assert review(c, call, rid)["state"] == "superseded"
    assert con(app, "agent-0001", "agent").get("/staff/approvals").json()["approvals"] == []


def test_the_takeover_row_is_never_an_approval_anyone_can_decide(cs):
    app, c = cs
    call = at_replace(app, c)
    take(app, call["call_id"])
    (rid, version), = app.state.store.conn.execute("SELECT id, version FROM hitl_reviews WHERE kind='takeover'")
    ann = con(app, "agent-0001", "agent")
    assert ann.get("/staff/approvals").json()["approvals"] == []
    assert ann.post(f"/staff/approvals/{rid}/claim", json={"version": version}).status_code == 403


def test_a_take_over_on_a_review_step_leaves_the_step_on_its_rejected_edge(tmp_path, monkeypatch):
    import os

    from fastapi.testclient import TestClient

    from review_flow_fixtures import review_flows
    from synapse.callstate.app import create_app
    from test_callstate_staff_wiring import ORIGIN, STAFF, Clock
    from test_review_step import _at_review
    from test_reviews import Room
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    monkeypatch.delenv("REVIEW_RULES_FILE", raising=False)
    f = tmp_path / "staff"
    f.write_text(STAFF + "\n")
    os.chmod(f, 0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    app = create_app(dispatcher=Room(), audit_path=str(tmp_path / "audit.jsonl"), clock=Clock(), flows_root=review_flows(tmp_path))
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    call, rid = _at_review(app, c)
    assert step(app, call) == "order_review"
    assert take(app, call["call_id"]).status_code == 200
    assert step(app, call) == "replace" and review(c, call, rid)["state"] == "superseded"


def test_a_chat_call_with_no_person_is_taken_with_its_history_and_no_token(cs):
    app, c = cs
    cid = c.post("/calls", json={"channel": "chat"}).json()["call_id"]
    r = take(app, cid)
    assert r.status_code == 200, r.text
    b = r.json()
    assert (b["kind"], b["token"], b["state"]) == ("chat", None, "live") and "history" in b
    e = app.state.escalation.store.open_escalation_of(cid)
    assert e.kind == "chat" and e.media_lost_since is None  # a chat taker keeps the call by beating


def test_the_taker_is_a_handler_of_the_call_for_separation_of_duties(cs):
    app, c = cs
    call = at_replace(app, c)
    take(app, call["call_id"])
    assert app.state.escalation.store.handlers_of(call["call_id"]) == ["sup-0001"]


def test_a_claim_whose_taker_lost_the_call_does_not_block_the_next_supervisor(cs):
    app, c = cs
    call = at_replace(app, c)
    cid = call["call_id"]
    take(app, cid, "sup-0001")
    eng = app.state.escalation
    clock = eng.clock
    eng.clock = lambda: clock() + 21  # sue never joined: R13 hands the call back, with no call-state mutate yet
    try:
        eng.tick()
    finally:
        eng.clock = clock
    assert take(app, cid, "agent-0003").status_code == 200  # inside sue's lease, but sue no longer holds the call
    assert eng.store.open_escalation_of(cid).owner == "agent-0003"
