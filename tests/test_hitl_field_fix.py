"""HITL phase 4: a person corrects the pending action's card from the desk. A closed field, the AI path's own eligibility, a
compare-and-set on what the person saw, a fresh read-back (the old yes is refused) and a masked audit row."""
import json

import pytest

from test_callstate_staff_wiring import H, peer_client, w
from test_reviews import RULES, act, at_replace, make, step


@pytest.fixture
def cs(tmp_path, monkeypatch):
    return make(tmp_path, monkeypatch, rules=None)


def desk(app, user="ann", role="agent"):
    c = peer_client(app, "console")
    c.headers.update({**H, "X-Staff-User": user, "X-Staff-Role": role, "X-Staff-Id": f"id-{user}"})
    return c


def fix(app, cid, value="card-2", current="card-1", **kw):
    return desk(app, **kw).post(f"/staff/calls/{cid}/correct", json={"field": "card", "value": value, "current": current})


def at_confirm(app, c):
    call = at_replace(app, c)
    assert act(c, call, "request_order_card").status_code == 200
    assert step(app, call) == "order_confirm"
    return call


def rows(tmp_path):
    return [json.loads(x) for x in (tmp_path / "audit.jsonl").read_text().splitlines()]


def test_the_desk_sees_the_pending_card_and_the_other_eligible_ones(cs):
    app, c = cs
    call = at_confirm(app, c)
    v = desk(app).get(f"/staff/calls/{call['call_id']}/correction").json()
    assert v["correction"] == {"action": "order_replacement_card", "field": "card",
                               "current": {"card": "card-1", "kind": "debit", "status": "active"},
                               "options": [{"card": "card-2", "kind": "credit", "status": "active"}]}
    assert "1111" not in json.dumps(v) and "2222" not in json.dumps(v)  # handles and kinds only, never the last 4


def test_a_correction_needs_a_fresh_yes_for_the_new_card_before_anything_runs(cs, tmp_path):
    app, c = cs
    call = at_confirm(app, c)
    cid = call["call_id"]
    r = fix(app, cid)
    assert r.status_code == 200, r.text
    assert r.json()["new"] == {"card": "card-2", "kind": "credit"}
    assert step(app, call) == "order_confirm"  # the same confirm step, a fresh window
    rec = c.get(f"/calls/{cid}/record", headers=w(call)).json()
    assert rec["pending"] == ["replace credit card"] and "correction" in rec
    rv = c.get(f"/calls/{cid}/review", params={"id": rec["correction"]["id"]}, headers=w(call)).json()
    assert (rv["state"], rv["card"], rv["kind"]) == ("edited", "card-2", "credit")  # the worker reads the new card back
    for name in ("confirm_order_card", "order_card"):  # the old card's yes and run: refused, so worker code asks again
        res = act(c, call, name, "card-1")
        assert (res.status_code, res.json()["detail"]) == (403, "detail corrected"), name
    assert act(c, call, "order_card", "card-2").status_code == 403  # no yes for the new card yet
    assert act(c, call, "confirm_order_card", "card-2").status_code == 200
    assert act(c, call, "order_card", "card-2").status_code == 200
    real = app.state.calls[cid]["handles"]["card-2"]
    assert app.state.bank.execute("SELECT card_id FROM card_orders").fetchall() == [(real,)]
    row = [x for x in rows(tmp_path) if x.get("action") == "field_fix"][-1]
    assert (row["outcome"], row["reason"], row["staff_user"], row["staff_role"], row["staff_id"]) == \
        ("allowed", "field corrected", "ann", "agent", "id-ann")
    assert "1111" not in json.dumps(row) and "2222" not in json.dumps(row)


@pytest.mark.parametrize("body,status", [
    ({"field": "card", "value": "card-1", "current": "card-1"}, 400),  # the same card
    ({"field": "card", "value": "card-9", "current": "card-1"}, 400),  # not one of the caller's cards
    ({"field": "card", "value": "card-2", "current": "card-2"}, 409),  # stale: the person saw another card
    ({"field": "tier", "value": "card-2", "current": "card-1"}, 422),  # identity, tier and verification are never editable
    ({"field": "card", "value": "4111111111111111", "current": "card-1"}, 422),
])
def test_a_bad_correction_changes_nothing(cs, body, status):
    app, c = cs
    call = at_confirm(app, c)
    r = desk(app).post(f"/staff/calls/{call['call_id']}/correct", json=body)
    assert r.status_code == status, r.text  # call-state's fixed staff codes: 400 bad_request, 409 conflict, 422 a bad body
    assert app.state.calls[call["call_id"]]["pending"]["card_id"] == app.state.calls[call["call_id"]]["handles"]["card-1"]


def test_two_people_correct_at_once_the_second_is_stale(cs):
    app, c = cs
    call = at_confirm(app, c)
    assert fix(app, call["call_id"]).status_code == 200
    r = fix(app, call["call_id"], user="bob")  # bob saw card-1 too
    assert (r.status_code, r.json()["error"]["code"]) == (409, "conflict")


def test_after_the_callers_yes_or_off_the_confirm_step_nothing_can_be_corrected(cs):
    app, c = cs
    call = at_confirm(app, c)
    assert act(c, call, "confirm_order_card").status_code == 200
    assert desk(app).get(f"/staff/calls/{call['call_id']}/correction").json()["correction"] is None
    assert fix(app, call["call_id"]).status_code == 409
    fresh = at_replace(app, c)  # no pending action at all
    assert fix(app, fresh["call_id"]).status_code == 409


def test_a_review_rule_cannot_be_bypassed_by_a_correction(tmp_path, monkeypatch):
    app, c = make(tmp_path, monkeypatch, rules=RULES)
    call = at_replace(app, c)
    assert "review" in act(c, call, "request_order_card").json()
    assert fix(app, call["call_id"]).status_code == 409  # the review's own edit picks the card


def test_the_correction_limit(cs):
    app, c = cs
    call = at_confirm(app, c)
    cur = "card-1"
    for i in range(3):
        nxt = "card-2" if cur == "card-1" else "card-1"
        assert fix(app, call["call_id"], value=nxt, current=cur).status_code == 200, i
        cur = nxt
    assert fix(app, call["call_id"], value="card-2" if cur == "card-1" else "card-1", current=cur).status_code == 409


def test_only_agent_and_supervisor_roles_and_unknown_calls_look_the_same(cs):
    app, c = cs
    call = at_confirm(app, c)
    assert fix(app, call["call_id"], role="admin").status_code == 403
    assert desk(app).get(f"/staff/calls/{'f' * 32}/correction").status_code == 409
    assert desk(app).get("/staff/calls/junk/correction").status_code == 409


def test_a_caller_no_after_a_correction_drops_it(cs):
    app, c = cs
    call = at_confirm(app, c)
    fix(app, call["call_id"])
    cid = call["call_id"]  # the caller moves on: a handoff ends the confirmation and the join drops the pending action
    assert c.post(f"/calls/{cid}/handoff", json={"to": "front_door"}, headers=w(call)).status_code == 200
    assert c.post(f"/calls/{cid}/joined", json={"agent": "front_door"}, headers=w(call)).status_code == 200
    assert "correction" not in c.get(f"/calls/{cid}/record", headers=w(call)).json()
    assert app.state.store.conn.execute("SELECT consumed_at IS NOT NULL FROM hitl_reviews WHERE kind='field_fix'").fetchone()[0] == 1
