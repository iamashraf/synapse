"""Gaps the tools lane handed to the wiring lane: ActionBody refuses unknown keys, open_dispute has its own branch (never the
catch-all write), and a second order of one card is refused, with the database's own constraint behind it on Postgres."""
import pytest

from synapse.policy import conditions
from test_callstate_flow_routes import act, env, new, to_lost_card, url, w  # noqa: F401 (env is a fixture)


def cards(app):
    return app.state.bank.execute("SELECT card_id, status FROM cards ORDER BY card_id").fetchall()


def test_an_action_body_with_an_unknown_key_is_422_and_changes_nothing(env):
    app, c, _, _ = env
    call = new(c)
    to_lost_card(c, call)
    r = c.post(url(call, "/action/request_freeze"), json={"card": "card-1", "confirm": True}, headers=w(call))
    assert r.status_code == 422
    assert app.state.calls[call["call_id"]]["pending"] is None


def test_open_dispute_past_the_policy_is_refused_never_a_card_write(env, monkeypatch):
    app, c, _, _ = env
    monkeypatch.setattr(conditions, "OFF", set())  # as if the registry turned it on before its own branch existed
    call = new(c)
    to_lost_card(c, call)
    before = cards(app)
    r = c.post(url(call, "/action/open_dispute"), json={"txn": "txn-1", "reason": "not mine"}, headers=w(call))
    assert r.status_code == 403
    assert cards(app) == before


def test_a_second_order_of_one_card_is_refused_and_the_database_refuses_a_bypass(tmp_path, monkeypatch):
    import psycopg
    from test_reviews import act as review_act, at_replace, make
    app, c = make(tmp_path, monkeypatch, rules=None)
    store = app.state.store
    with app.state.lock, store.tx():
        store.conn.execute("INSERT INTO card_orders(card_id, customer_id) VALUES(?,?)", ("CARD-1001-A", "C1001"))
    call = at_replace(app, c)
    r = review_act(c, call, "request_order_card")
    assert (r.status_code, r.json()["detail"]) == (403, "already ordered")
    if store.backend == "postgres":  # B1's UNIQUE(card_id): a write that skipped the check still cannot double the order
        with pytest.raises(psycopg.errors.UniqueViolation), app.state.lock, store.tx():
            store.conn.execute("INSERT INTO card_orders(card_id, customer_id) VALUES(?,?)", ("CARD-1001-A", "C1001"))
    assert app.state.bank.execute("SELECT count(*) FROM card_orders WHERE card_id='CARD-1001-A'").fetchone()[0] == 1


def test_a_stuck_lock_holder_turns_waiters_into_a_503_that_changes_nothing(env, monkeypatch):
    """lock-design D6: mutate entry and the gates wait at most LOCK_WAIT_S for the app lock."""
    import threading
    from synapse.callstate import app as app_mod
    app, c, _, _ = env
    call = new(c)
    monkeypatch.setattr(app_mod, "LOCK_WAIT_S", 0.3)
    held, release = threading.Event(), threading.Event()

    def stuck():
        with app.state.lock:
            held.set()
            release.wait(10)
    t = threading.Thread(target=stuck)
    t.start()
    held.wait(5)
    before = dict(app.state.calls[call["call_id"]])
    try:
        r = c.post(url(call, "/handoff"), json={"to": "lost_card"}, headers=w(call))
        assert (r.status_code, r.json()["detail"]) == (503, "lock busy")
        assert app.state.calls[call["call_id"]] == before
    finally:
        release.set()
        t.join(10)
    assert c.post(url(call, "/handoff"), json={"to": "lost_card"}, headers=w(call)).status_code == 200


def test_a_built_in_tool_past_its_max_calls_is_refused_and_the_call_goes_to_a_person(env, monkeypatch):
    """ToolSpec.max_calls is enforced by call-state (list_cards: 6 per call); the refusal raises the fault escalation."""
    from synapse.tools.spec import builtin_specs
    app, c, _, tmp = env
    raised = []
    call = new(c)
    to_lost_card(c, call)
    monkeypatch.setattr(app.state, "escalation", type("Eng", (), {
        "trigger": lambda self, *a, **k: raised.append(a[:4]) or type("M", (), {"eid": "e1"})(),
        "mode": lambda self, cid: "active", "call_ended": lambda self, cid: None})(), raising=False)
    cap = builtin_specs()["list_cards"].max_calls
    for _ in range(cap):
        assert c.post(url(call, "/action/list_cards"), json={"card": ""}, headers=w(call)).status_code == 200
    r = c.post(url(call, "/action/list_cards"), json={"card": ""}, headers=w(call))
    assert (r.status_code, r.json()["detail"]) == (403, "call cap reached")
    assert raised == [(call["call_id"], "lost_card", "ai_flag", "cannot_help")]


def test_a_built_in_tools_call_count_survives_a_restart(env):
    """The per-call count is stored with the call: a restart never hands a capped call a fresh allowance."""
    from synapse.tools.spec import builtin_specs
    from test_callstate_flow_routes import restart
    app, c, _, tmp = env
    call = new(c)
    to_lost_card(c, call)
    cap = builtin_specs()["list_cards"].max_calls
    for _ in range(cap):
        assert c.post(url(call, "/action/list_cards"), json={"card": ""}, headers=w(call)).status_code == 200
    app2, c2 = restart(tmp)
    assert app2.state.calls[call["call_id"]]["tool_calls"] == {"list_cards": cap, "bank.list_cards": cap}  # per tool and per action (policy max_calls)
    r = c2.post(url(call, "/action/list_cards"), json={"card": ""}, headers=w(call))
    assert (r.status_code, r.json()["detail"]) == (403, "call cap reached")


def test_forget_runs_only_on_the_callers_recorded_yes_once(tmp_path):
    from test_voice_callstate import keypad, make_env, record
    e = make_env(tmp_path, memory_delete=lambda customer_id: 0)
    assert keypad(e).status_code == 200 and record(e)["tier"] == "strong_verified"
    r = e.c.post(f"/calls/{e.id}/forget", headers=e.auth)
    assert (r.status_code, r.json()["detail"]) == (403, "not confirmed")  # no yes: nothing deleted
    assert e.c.post(f"/calls/{e.id}/forget/confirm", json={"scope": "voice"}, headers=e.auth).status_code == 200
    assert e.c.post(f"/calls/{e.id}/forget", headers=e.auth).status_code == 403  # a yes to the voice scope only
    assert e.c.post(f"/calls/{e.id}/forget/confirm", json={"scope": "everything"}, headers=e.auth).status_code == 200
    assert e.c.post(f"/calls/{e.id}/forget", headers=e.auth).json() == {"done": True}
    assert e.c.post(f"/calls/{e.id}/forget", headers=e.auth).status_code == 403  # spent: one yes, one forget


@pytest.mark.parametrize("reason", ["caller_asked", "caller_need", "out_of_scope", "task_done", "other"])
def test_a_handoff_carries_its_closed_reason_into_call_states_own_row(env, reason):
    import json
    app, c, _, tmp = env
    call = new(c)
    assert c.post(url(call, "/handoff"), json={"to": "lost_card", "reason": reason}, headers=w(call)).status_code == 200
    rows = [json.loads(x) for x in (tmp / "audit.jsonl").read_text().splitlines()]
    [row] = [r for r in rows if r["action"] == "handoff" and r["outcome"] == "allowed"]
    assert row["route_reason"] == reason


def test_a_handoff_reason_outside_the_closed_set_is_422_and_changes_nothing(env):
    app, c, _, _ = env
    call = new(c)
    r = c.post(url(call, "/handoff"), json={"to": "lost_card", "reason": "because the model said so"}, headers=w(call))
    assert r.status_code == 422 and app.state.calls[call["call_id"]]["pending_handoff"] is None
    assert c.post(url(call, "/handoff"), json={"to": "lost_card"}, headers=w(call)).status_code == 200  # no reason: as before
