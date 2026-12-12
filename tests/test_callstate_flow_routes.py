"""Call-state flow routes, side effects and policy, on the committed lost_card_line v002 (Task 7b)."""
import statedb
import json

import pytest
from fastapi.testclient import TestClient

from flow_registry_fixtures import v002_flows
from synapse.policy import calls as policy
from synapse.callstate.customer_refs import ref_of
from synapse.callstate.app import create_app
from synapse.tls.policies import FLOW_ROUTES
from synapse.flow.catalogue import DEFAULT

ORIGIN = "http://127.0.0.1:8800"


class Dispatcher:
    def dispatch(self, agent_name, room, metadata):
        pass


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def env(tmp_path):
    clk = Clock()
    app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "audit.jsonl"), clock=clk,
                     flows_root=v002_flows(tmp_path))
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    return app, c, clk, tmp_path


def audit_rows(tmp):
    return [json.loads(x) for x in (tmp / "audit.jsonl").read_text().splitlines()]


def w(call, sid="PA_first"):
    return {"Authorization": f"Bearer {call['worker_token']}", "X-Caller-Sid": sid}


def url(call, tail=""):
    return f"/calls/{call['call_id']}{tail}"


def new(c, verified=True):
    call = c.post("/calls").json()
    call["worker_token"] = c.app.state.calls[call["call_id"]]["worker_token"]
    assert c.post(url(call, "/caller_joined"), json={"sid": "PA_first"}, headers=w(call)).status_code == 200
    if verified:
        r = c.post(url(call, "/verify"), json={"customer_id": "C1001", "pin": "4821", "card_last4": "1111"},
                   headers={"X-Keypad-Token": call["keypad_token"]})
        assert r.status_code == 200
    return call


def to_lost_card(c, call):
    assert c.post(url(call, "/handoff"), json={"to": "lost_card"}, headers=w(call)).status_code == 200
    r = c.post(url(call, "/joined?flow=true"), json={"agent": "lost_card"}, headers=w(call))
    assert r.status_code == 200
    return r.json()


def act(c, call, name, card="card-1", flow=True):
    return c.post(url(call, f"/action/{name}" + ("?flow=true" if flow else "")), json={"card": card}, headers=w(call))


def position(c, call):
    r = c.get(url(call, "/flow"), headers=w(call))
    assert r.status_code == 200, r.text
    return r.json()


def event(c, call, ev, step, seq):
    return c.post(url(call, "/flow/event"), json={"event": ev, "from_step": step, "seq": seq}, headers=w(call))


def tamper(app, call, fn):
    fn(app.state.calls[call["call_id"]]["flow"]["doc"]["steps"])


# ---- routes -----------------------------------------------------------------------------------------------------

def test_flow_route_needs_worker_token(env):
    app, c, _, _ = env
    call = new(c)
    bodies = {"/flow/event": {"event": "ok", "from_step": "front", "seq": 0}, "/flow/entered": {"step": "front"},
              "/flow/spoken": {"step": "front", "interrupted": False, "chars": 1}}
    for tail, send in (("/flow", c.get), ("/flow/graph", c.get), ("/flow/turn", c.post), ("/flow/event", c.post),
                       ("/flow/entered", c.post), ("/flow/spoken", c.post)):
        path, kw = url(call, tail), ({"json": bodies[tail]} if tail in bodies else {})
        assert send(path, **kw).status_code == 403, path
        assert send(path, headers={"Authorization": "Bearer nope"}, **kw).status_code == 403, path
        assert send(path, headers={"X-Keypad-Token": call["keypad_token"]}, **kw).status_code == 403, path


def test_flow_get_returns_position_and_hides_tokens(env):
    _, c, _, _ = env
    call = new(c)
    r = c.get(url(call, "/flow"), headers=w(call))
    body = r.json()
    assert (body["line"], body["flow"], body["version"], body["step"], body["type"], body["seq"]) == \
        ("main", "lost_card_line", "v002", "front", "agent", 0)
    assert 0 < body["deadline_in"] <= 1800 and body["effects_done"] is False and body["turns"] == 0
    assert call["worker_token"] not in r.text and call["keypad_token"] not in r.text and "doc" not in body


def test_view_carries_the_step_body_for_an_agent_and_a_confirm_step(env):
    _, c, _, _ = env
    call = new(c)
    front = position(c, call)
    assert front["body"] == {
        "type": "agent", "agent": "front_door", "tools": ["check_verification"], "entry_line": "GREETING",
        "max_turns": 500, "timeout_s": 1800, "handoffs": ["lost_card"],
        "on": {"handoff_lost_card": "lost_card", "timeout": "bye", "max_turns": "bye"},
        "lines": {"handoff_lost_card": "TRANSFER_LINE"}}
    assert len(front["sha256"]) == 64
    joined = to_lost_card(c, call)
    assert joined["flow"]["body"]["tools"] == ["list_cards", "request_freeze", "recall_memory"]  # every flow response
    confirm = act(c, call, "request_freeze").json()["flow"]
    assert confirm["body"] == {
        "type": "confirm", "action": "request_freeze", "timeout_s": 120,
        "on": {"yes": "freeze", "no": "lost_card", "unclear": "lost_card", "failed": "lost_card", "timeout": "lost_card"},
        "lines": {"no": "FREEZE_NOT_CONFIRMED", "unclear": "FREEZE_NOT_CONFIRMED", "failed": "FREEZE_FAILED",
                  "timeout": "FREEZE_NOT_CONFIRMED"}}
    assert confirm["sha256"] == front["sha256"]  # the pinned doc's hash, whatever the step
    assert call["worker_token"] not in json.dumps(confirm)


def test_event_not_in_step_409(env):
    _, c, _, _ = env
    call = new(c)
    r = event(c, call, "ok", "front", 0)
    assert (r.status_code, r.json()["detail"]) == (409, "event_not_in_step")


def test_event_pattern_refused_422(env):
    _, c, _, _ = env
    call = new(c)
    assert event(c, call, "Bad Event", "front", 0).status_code == 422
    assert event(c, call, "ok", "Front!", 0).status_code == 422
    assert event(c, call, "ok", "front", -1).status_code == 422


@pytest.mark.parametrize("ev", ["handoff_lost_card", "confirm_request_freeze", "yes", "invented"])
def test_flow_event_refuses_callstate_owned_events(env, ev):
    _, c, _, tmp = env
    call = new(c)
    assert event(c, call, ev, "front", 0).status_code == 403
    assert position(c, call)["step"] == "front"
    assert ("flow", "refused") in [(a["action"], a["outcome"]) for a in audit_rows(tmp)]


def test_event_repeat_is_noop_and_stale_seq_is_409(env):
    _, c, clk, tmp = env
    call = new(c)
    clk.t += 1801
    first = event(c, call, "timeout", "front", 0)
    assert first.status_code == 200 and first.json()["step"] == "bye" and first.json()["seq"] == 1
    again = event(c, call, "timeout", "front", 0)  # the same {event, from_step, seq}
    assert again.status_code == 200 and again.json() == first.json()
    assert sum(a["action"] == "flow" and a["outcome"] == "enter" for a in audit_rows(tmp)) == 1
    assert event(c, call, "timeout", "front", 5).status_code == 409  # a seq nobody holds


def test_timeout_event_not_due_409(env):
    _, c, clk, tmp = env
    call = new(c)
    clk.t += 10
    r = event(c, call, "timeout", "front", 0)
    assert (r.status_code, r.json()["detail"]) == (409, "not_due")
    assert ("flow", "refused", "not_due") in [(a["action"], a["outcome"], a["reason"]) for a in audit_rows(tmp)]


def away(c, call, ev, step, seq):
    return c.post(url(call, "/flow/event"), json={"event": ev, "from_step": step, "seq": seq, "away": True}, headers=w(call))


def test_an_away_caller_takes_the_timeout_edge_to_the_end_now_and_is_audited(env):
    _, c, clk, tmp = env
    call = new(c)
    clk.t += 10
    r = away(c, call, "timeout", "front", 0)
    assert r.status_code == 200 and r.json()["step"] == "bye" and r.json()["path"][-1]["event"] == "timeout"
    assert ("flow", "away", "caller away") in [(a["action"], a["outcome"], a["reason"]) for a in audit_rows(tmp)]


@pytest.mark.parametrize("ev", ["max_turns", "unclear"])
def test_away_takes_only_the_timeout_edge(env, ev):
    _, c, _, tmp = env
    call = new(c)
    r = away(c, call, ev, "front", 0)
    assert (r.status_code, r.json()["detail"]) == (409, "not_due") and position(c, call)["step"] == "front"
    assert ("flow", "away") not in [(a["action"], a["outcome"]) for a in audit_rows(tmp)]


def test_away_never_moves_a_step_whose_timeout_is_not_an_end(env):
    _, c, _, _ = env
    call = new(c)
    to_lost_card(c, call)
    confirm = act(c, call, "request_freeze").json()["flow"]  # its timeout goes back to lost_card
    r = away(c, call, "timeout", confirm["step"], confirm["seq"])
    assert (r.status_code, r.json()["detail"]) == (409, "not_due") and position(c, call)["step"] == "freeze_confirm"


def test_turn_counts_and_moves_on_max_turns(env):
    app, c, _, _ = env
    call = new(c)
    tamper(app, call, lambda s: s["front"].update(max_turns=2))
    assert [c.post(url(call, "/flow/turn"), headers=w(call)).json()["turns"] for _ in range(2)] == [1, 2]
    over = c.post(url(call, "/flow/turn"), headers=w(call)).json()
    assert (over["step"], over["turns"]) == ("bye", 0)


def test_lazy_expiry_moves_on_timeout(env):
    _, c, clk, tmp = env
    call = new(c)
    clk.t += 1801
    assert position(c, call)["step"] == "bye"
    assert any(a["action"] == "flow" and a["reason"] == "bye" for a in audit_rows(tmp))


def test_expired_position_refuses_actions_and_is_seen_by_record(env):
    _, c, clk, _ = env
    call = new(c)
    to_lost_card(c, call)
    clk.t += 1801
    assert act(c, call, "list_cards").status_code == 403  # the step is now `bye`: nothing is granted
    assert c.get(url(call, "/record"), headers=w(call)).status_code == 200
    assert position(c, call)["step"] == "bye"


def test_handoff_outside_step_list_refused_403(env):
    app, c, _, _ = env
    call = new(c)
    tamper(app, call, lambda s: s["front"]["on"].pop("handoff_lost_card"))
    r = c.post(url(call, "/handoff"), json={"to": "lost_card"}, headers=w(call))
    assert (r.status_code, r.json()["detail"]) == (403, "not in this step")
    assert app.state.calls[call["call_id"]]["record"].hops == 0


def test_handoff_ping_pong_hits_the_hop_limit_and_queues_a_person(env):
    """front <-> lost_card never trips max_turns (turns reset on every move): the hop limit (default 6) stops it."""
    app, c, _, _ = env
    call = new(c)
    for i in range(6):
        to, other = ("lost_card", "front_door") if i % 2 == 0 else ("front_door", "lost_card")
        assert c.post(url(call, "/handoff"), json={"to": to}, headers=w(call)).status_code == 200
        assert c.post(url(call, "/joined?flow=true"), json={"agent": to}, headers=w(call)).status_code == 200
    r = c.post(url(call, "/handoff"), json={"to": "lost_card"}, headers=w(call))
    assert (r.status_code, r.json()["detail"]) == (403, "hop limit reached")


def test_refused_handoff_logs_the_reason_code_and_no_body(env, caplog):
    app, c, _, _ = env
    call = new(c)
    tamper(app, call, lambda s: s["front"]["on"].pop("handoff_lost_card"))
    with caplog.at_level("WARNING", logger="synapse.callstate"):
        c.post(url(call, "/handoff"), json={"to": "lost_card"}, headers=w(call))
        c.post(url(call, "/handoff"), json={"to": "zz-body-marker"}, headers=w(call))
    assert f"handoff refused: not in this step (call {call['call_id'][:8]})" in caplog.text
    assert "zz-body-marker" not in caplog.text and "lost_card" not in caplog.text and call["worker_token"] not in caplog.text


def test_handoff_joined_moves_position_and_response_has_flow(env):
    _, c, _, _ = env
    call = new(c)
    joined = to_lost_card(c, call)
    assert joined["flow"]["step"] == "lost_card" and joined["active"] == "lost_card"
    assert position(c, call)["step"] == "lost_card"
    plain = c.post(url(call, "/joined"), json={"agent": "lost_card"}, headers=w(call))
    assert plain.status_code == 409  # nothing pending now; and without ?flow the body has no flow field


def test_request_freeze_moves_to_confirm_step_and_response_has_flow(env):
    _, c, _, _ = env
    call = new(c)
    to_lost_card(c, call)
    r = act(c, call, "request_freeze").json()
    assert (r["card"], r["flow"]["step"], r["flow"]["type"]) == ("card-1", "freeze_confirm", "confirm")
    assert "flow" not in act(c, call, "list_cards", flow=False).json()


def test_confirm_yes_moves_to_the_action_step_and_the_run_returns_to_the_agent(env):
    _, c, _, tmp = env
    call = new(c)
    to_lost_card(c, call)
    act(c, call, "request_freeze")
    yes = act(c, call, "confirm_freeze").json()
    assert yes["flow"]["step"] == "freeze" and yes["flow"]["type"] == "action"
    done = act(c, call, "freeze_card").json()
    assert done["status"] == "frozen" and done["flow"]["step"] == "lost_card"
    assert [t["step"] for t in position(c, call)["path"]] == ["front", "lost_card", "freeze_confirm", "freeze", "lost_card"]
    rows = [(a["action"], a["outcome"], a.get("step")) for a in audit_rows(tmp)]
    assert ("request_freeze", "allowed", "freeze_confirm") in rows and ("confirm_freeze", "allowed", "freeze") in rows
    assert ("freeze_card", "allowed", "lost_card") in rows  # the move rides on the action's own audit row


def test_apply_refusal_blocks_action_before_bank_change(env):
    app, c, _, _ = env
    call = new(c)
    to_lost_card(c, call)
    tamper(app, call, lambda s: s["lost_card"]["on"].pop("confirm_request_freeze"))
    r = act(c, call, "request_freeze")
    assert r.status_code == 403 and r.json()["detail"] == "not in this step"
    assert app.state.calls[call["call_id"]]["pending"] is None  # nothing was asked
    assert position(c, call)["step"] == "lost_card"
    assert app.state.bank.execute("SELECT status FROM cards WHERE card_id='CARD-1001-A'").fetchone()[0] == "active"


def test_yes_refused_by_the_flow_leaves_the_confirmation_unrecorded(env):
    app, c, _, _ = env
    call = new(c)
    to_lost_card(c, call)
    act(c, call, "request_freeze")
    tamper(app, call, lambda s: s["freeze_confirm"]["on"].pop("yes"))
    assert act(c, call, "confirm_freeze").status_code == 403
    assert app.state.calls[call["call_id"]]["pending"]["confirmed_at"] is None
    assert act(c, call, "freeze_card").status_code == 403


def test_action_step_runs_the_bank_call_once(env):
    app, c, _, tmp = env
    call = new(c)
    to_lost_card(c, call)
    act(c, call, "request_freeze"); act(c, call, "confirm_freeze")
    assert act(c, call, "freeze_card").status_code == 200
    assert act(c, call, "freeze_card").status_code == 403  # a repeat is refused: the confirmation is spent
    allowed = [a for a in audit_rows(tmp) if a["action"] == "freeze_card" and a["outcome"] == "allowed"]
    assert len(allowed) == 1


def test_a_refused_run_takes_the_refused_edge(env):
    app, c, _, _ = env
    call = new(c)
    to_lost_card(c, call)
    act(c, call, "request_freeze"); act(c, call, "confirm_freeze")
    app.state.calls[call["call_id"]]["pending"]["confirmed_at"] -= 10_000  # the yes went stale
    assert act(c, call, "freeze_card").status_code == 403
    assert position(c, call)["step"] == "lost_card"


def test_an_action_step_that_never_runs_ends_on_its_error_edge(env):
    _, c, clk, _ = env
    call = new(c)
    to_lost_card(c, call)
    act(c, call, "request_freeze"); act(c, call, "confirm_freeze")
    clk.t += 31  # the action step's timeout_s is 30
    assert position(c, call)["step"] == "lost_card"


def test_a_freeze_after_the_action_step_timed_out_is_refused(env):
    app, c, clk, _ = env
    call = new(c)
    to_lost_card(c, call)
    act(c, call, "request_freeze"); act(c, call, "confirm_freeze")
    clk.t += 31  # the action step's timeout_s is 30; the yes itself (120 s) is still fresh
    assert position(c, call)["step"] == "lost_card"
    r = act(c, call, "freeze_card")
    assert (r.status_code, r.json()["detail"]) == (403, "not confirmed")
    assert app.state.bank.execute("SELECT status FROM cards WHERE card_id='CARD-1001-A'").fetchone()[0] == "active"


def test_a_freeze_after_the_action_step_was_abandoned_is_refused(env):
    app, c, _, _ = env
    call = new(c)
    to_lost_card(c, call)
    act(c, call, "request_freeze"); act(c, call, "confirm_freeze")
    assert act(c, call, "list_cards").status_code == 200  # a new request ends the waiting action step on `error`
    assert act(c, call, "freeze_card").status_code == 403
    assert app.state.bank.execute("SELECT status FROM cards WHERE card_id='CARD-1001-A'").fetchone()[0] == "active"


def test_a_freeze_for_another_card_after_yes_is_refused(env):
    app, c, _, _ = env
    call = new(c)
    to_lost_card(c, call)
    act(c, call, "list_cards")
    act(c, call, "request_freeze", card="card-1"); act(c, call, "confirm_freeze", card="card-1")
    r = act(c, call, "freeze_card", card="card-2")
    assert r.status_code == 403
    rows = dict(app.state.bank.execute("SELECT card_id,status FROM cards WHERE customer_id='C1001'").fetchall())
    assert set(rows.values()) == {"active"}
    assert position(c, call)["step"] == "lost_card"  # the refused run took the action step's `refused` edge


def test_confirm_freeze_for_another_card_than_the_pending_one_is_refused(env):
    app, c, _, _ = env
    call = new(c)
    to_lost_card(c, call)
    act(c, call, "request_freeze", card="card-1")
    pending = dict(app.state.calls[call["call_id"]]["pending"])
    before = position(c, call)
    r = act(c, call, "confirm_freeze", card="card-2")
    assert r.status_code == 403
    assert app.state.calls[call["call_id"]]["pending"] == pending and pending["confirmed_at"] is None
    assert position(c, call) == before
    rows = dict(app.state.bank.execute("SELECT card_id,status FROM cards WHERE customer_id='C1001'").fetchall())
    assert set(rows.values()) == {"active"}


def test_a_yes_at_the_confirm_timeout_edge_is_refused(env):
    app, c, clk, _ = env
    call = new(c)
    to_lost_card(c, call)
    act(c, call, "request_freeze")
    clk.t += 120  # freeze_confirm timeout_s is 120: the clock moves first, then the yes arrives
    r = act(c, call, "confirm_freeze")
    assert r.status_code == 403
    assert app.state.calls[call["call_id"]]["pending"]["confirmed_at"] is None
    assert act(c, call, "freeze_card").status_code == 403


def test_a_new_request_ends_a_confirmation_that_was_never_reported(env):
    # until the worker reports outcomes itself, call-state takes the confirm step's own unclear edge
    _, c, _, _ = env
    call = new(c)
    to_lost_card(c, call)
    act(c, call, "request_freeze")
    assert act(c, call, "list_cards").status_code == 200
    assert position(c, call)["step"] == "lost_card"
    assert act(c, call, "request_freeze").json()["flow"]["step"] == "freeze_confirm"


@pytest.mark.parametrize("card", ["card-9", "CARD-1001-A"])
def test_a_refused_request_freeze_does_not_move_the_confirmation(env, card):
    app, c, _, _ = env
    call = new(c)
    to_lost_card(c, call)
    act(c, call, "request_freeze")
    before = (position(c, call), app.state.calls[call["call_id"]]["pending"])
    assert act(c, call, "request_freeze", card=card).status_code == 403  # an unknown handle: the model's input
    assert (position(c, call), app.state.calls[call["call_id"]]["pending"]) == before
    assert position(c, call)["step"] == "freeze_confirm"


def test_a_refused_handoff_leaves_the_position(env):
    app, c, _, _ = env
    call = new(c)
    to_lost_card(c, call)
    act(c, call, "request_freeze")
    tamper(app, call, lambda s: s["lost_card"]["on"].pop("handoff_front_door"))  # the step the abandon returns to lists none
    before = position(c, call)
    r = c.post(url(call, "/handoff"), json={"to": "front_door"}, headers=w(call))
    assert (r.status_code, r.json()["detail"]) == (403, "not in this step")
    assert position(c, call) == before and before["step"] == "freeze_confirm"


def test_handoff_while_a_confirmation_waits_ends_it(env):
    _, c, _, _ = env
    call = new(c)
    to_lost_card(c, call)
    act(c, call, "request_freeze")
    assert c.post(url(call, "/handoff"), json={"to": "front_door"}, headers=w(call)).status_code == 200
    assert c.post(url(call, "/joined?flow=true"), json={"agent": "front_door"}, headers=w(call)).json()["flow"]["step"] == "front"


# ---- policy: a flow can only restrict ------------------------------------------------------------------------------

@pytest.mark.parametrize("action", ["list_cards", "request_freeze", "confirm_freeze", "freeze_card"])
def test_tampered_pin_cannot_grant_a_bank_action_to_the_front_step(env, action):
    app, c, _, _ = env
    call = new(c)
    # the pinned document now grants every bank tool to the front door's step (a hand-edited pin)
    tamper(app, call, lambda s: s["front"].update(tools=["check_verification", "list_cards", "request_freeze"]))
    r = act(c, call, action)
    assert r.status_code == 403 and r.json()["detail"] == "not allowed for front_door"  # action_refusal still speaks first
    assert app.state.bank.execute("SELECT status FROM cards WHERE card_id='CARD-1001-A'").fetchone()[0] == "active"


@pytest.mark.parametrize("action", ["list_cards", "request_freeze", "confirm_freeze", "freeze_card"])
def test_flow_that_does_not_grant_an_action_refuses_it_though_policy_allows(env, action):
    app, c, _, _ = env
    call = new(c)
    to_lost_card(c, call)
    tamper(app, call, lambda s: s["lost_card"].update(tools=["recall_memory"]))
    r = act(c, call, action)
    assert r.status_code == 403 and r.json()["detail"] == "not in this step"


def test_flow_refusal_is_extra_not_replacement():
    step = {"type": "agent", "tools": ["list_cards", "request_freeze"], "handoffs": []}
    assert policy.flow_refusal(step, "list_cards", DEFAULT) is None
    assert policy.flow_refusal(step, "freeze_card", DEFAULT) is None  # the tool grants it: policy and tier decide the rest
    assert policy.flow_refusal({"type": "agent", "tools": [], "handoffs": []}, "list_cards", DEFAULT) == "not in this step"
    assert policy.flow_refusal(None, "list_cards", DEFAULT) == "no flow"  # no flow means refusal
    assert policy.flow_refusal({"type": "end"}, "list_cards", DEFAULT) == "not in this step"
    assert policy.flow_refusal({"type": "action", "action": "freeze_card"}, "freeze_card", DEFAULT) is None
    assert policy.flow_refusal({"type": "action", "action": "freeze_card"}, "list_cards", DEFAULT) == "not in this step"
    assert policy.flow_handoff_refusal(None, "lost_card") == "not in this step"


# ---- spoken, trace, view, routes ----------------------------------------------------------------------------------

def test_spoken_for_wrong_step_409_and_stores_no_text(env):
    app, c, _, _ = env
    call = new(c)
    body = {"step": "lost_card", "interrupted": True, "chars": 12}
    assert c.post(url(call, "/flow/spoken"), json=body, headers=w(call)).status_code == 409
    ok = c.post(url(call, "/flow/spoken"), json={**body, "step": "front"}, headers=w(call))
    assert ok.status_code == 200 and ok.json()["path"][-1]["interrupted"] is True
    assert c.post(url(call, "/flow/spoken"), json={**body, "step": "front", "text": "hello"}, headers=w(call)).status_code == 422
    stored = app.state.calls[call["call_id"]]["flow"]["trace"]
    assert all(set(t) <= {"step", "event", "at", "interrupted", "chars"} for t in stored)  # a count, never text
    assert position(c, call)["step"] == "front"  # a talk-over moves nothing


def test_a_line_that_finishes_after_the_move_is_kept_under_the_step_that_spoke_it(env):
    # the live case: a person takes the call, call-state moves the position, then the worker's last line finishes playing
    app, c, _, _ = env
    call = new(c)
    to_lost_card(c, call)
    body = {"step": "front", "interrupted": True, "chars": 12}
    r = c.post(url(call, "/flow/spoken"), json=body, headers=w(call))  # 200: the route's outcome row is ok, not an error
    assert r.status_code == 200 and r.json()["step"] == "lost_card"  # the position does not move back
    trace = app.state.calls[call["call_id"]]["flow"]["trace"]
    assert trace[-2]["step"] == "lost_card" and trace[-1] == {**trace[-1], "step": "front", "event": "spoken"}  # under its own step
    assert c.post(url(call, "/flow/spoken"), json={**body, "step": "freeze"}, headers=w(call)).status_code == 409  # never visited


def test_entered_marks_effects_done(env):
    _, c, _, _ = env
    call = new(c)
    assert c.post(url(call, "/flow/entered"), json={"step": "lost_card"}, headers=w(call)).status_code == 409
    assert c.post(url(call, "/flow/entered"), json={"step": "front"}, headers=w(call)).json()["effects_done"] is True


def test_entered_started_marks_the_line_playing_not_done(env):
    app, c, _, _ = env
    call = new(c)
    r = c.post(url(call, "/flow/entered"), json={"step": "front", "started": True}, headers=w(call))
    part = app.state.calls[call["call_id"]]["flow"]
    assert r.status_code == 200 and r.json()["effects_done"] is False and part["started"] == r.json()["seq"]
    assert c.post(url(call, "/flow/entered"), json={"step": "front", "started": "x"}, headers=w(call)).status_code == 422
    assert c.post(url(call, "/flow/entered"), json={"step": "front", "chars": 1}, headers=w(call)).status_code == 422


def test_trace_capped_at_200_and_view_has_path_last_50(env):
    app, c, _, _ = env
    call = new(c)
    for i in range(230):
        r = c.post(url(call, "/flow/spoken"), json={"step": "front", "interrupted": False, "chars": i}, headers=w(call))
    assert len(app.state.calls[call["call_id"]]["flow"]["trace"]) == 200
    assert len(r.json()["path"]) == 50 and r.json()["path"][-1]["chars"] == 229


def test_console_read_route_gives_position_on_the_pinned_graph(env):
    _, c, _, _ = env
    call = new(c)
    to_lost_card(c, call)
    body = c.get(url(call, "/flow/graph"), headers=w(call)).json()
    assert set(body) == {"position", "graph"} and body["position"]["step"] == "lost_card"
    assert {n["id"] for n in body["graph"]["nodes"]} == {"front", "lost_card", "freeze_confirm", "freeze", "bye"}
    assert {"from": "freeze", "event": "ok", "to": "lost_card", "line": "FROZEN_LINE"} in body["graph"]["edges"]


def test_flow_routes_are_listed_as_internal(env):
    app, _, _, _ = env
    paths = {r.path for r in app.routes}
    assert {r.split(" ", 1)[1] for r in FLOW_ROUTES} <= paths and len(FLOW_ROUTES) == 7


def test_flow_routes_refuse_an_ended_call(env):
    _, c, _, _ = env
    call = new(c)
    c.post(url(call, "/end"), headers=w(call))
    assert c.post(url(call, "/flow/turn"), headers=w(call)).status_code == 409


# ---- durable: the position survives a restart ----------------------------------------------------------------------

def restart(tmp):
    app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp / "audit.jsonl"), flows_root=v002_flows(tmp))
    return app, TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})


def test_position_survives_a_restart(env):
    _, c, _, tmp = env
    call = new(c)
    to_lost_card(c, call)
    act(c, call, "request_freeze")
    before = position(c, call)
    _, c2 = restart(tmp)
    after = position(c2, call)
    assert (after["step"], after["seq"], after["sha256"], after["path"]) == \
        (before["step"], before["seq"], before["sha256"], before["path"])
    assert 0 < after["deadline_in"] <= 120  # the step's window starts again


def test_a_yes_does_not_survive_a_restart_so_the_flow_waits_for_it_again(env):
    _, c, _, tmp = env
    call = new(c)
    to_lost_card(c, call)
    act(c, call, "request_freeze"); act(c, call, "confirm_freeze")
    assert position(c, call)["step"] == "freeze"
    _, c2 = restart(tmp)
    assert position(c2, call)["step"] == "freeze_confirm"  # the store dropped the yes; the position goes back with it
    assert act(c2, call, "freeze_card").status_code == 403
    assert act(c2, call, "confirm_freeze").json()["flow"]["step"] == "freeze"
    assert act(c2, call, "freeze_card").json()["status"] == "frozen"


def test_a_stored_flow_that_no_longer_verifies_is_dropped_and_refuses_everything(env):
    app, c, _, tmp = env
    call = new(c, verified=False)
    tamper(app, call, lambda s: s["front"].update(max_turns=3))  # edited without its hash
    c.post(url(call, "/verify"), json={"customer_id": "C1001", "pin": "4821", "card_last4": "1111"},
           headers={"X-Keypad-Token": call["keypad_token"]})  # any change saves the call
    stored = statedb.one("SELECT flow FROM calls", path=tmp / "state.db")[0]
    assert '"max_turns": 3' in stored or '"max_turns":3' in stored
    _, c2 = restart(tmp)
    assert c2.get(url(call, "/flow"), headers=w(call)).status_code == 404
    c2.post(url(call, "/handoff"), json={"to": "lost_card"}, headers=w(call))
    assert act(c2, call, "list_cards").status_code == 403


def test_the_action_step_leaving_without_its_run_spends_the_yes(env):
    _, c, clk, _ = env
    call = new(c)
    to_lost_card(c, call)
    act(c, call, "request_freeze")
    assert act(c, call, "confirm_freeze").json()["flow"]["step"] == "freeze"
    clk.t += 31  # the step times out without its run (a worker can no longer end it with ok/refused/error)
    assert position(c, call)["step"] == "lost_card"
    assert act(c, call, "freeze_card").status_code == 403
    assert c.app.state.bank.execute("SELECT status FROM cards WHERE card_id='CARD-1001-A'").fetchone()[0] == "active"


@pytest.mark.parametrize("from_step,seq", [("front", 5), ("lost_card", 0)])  # seq wrong, then from_step wrong
def test_a_stale_position_is_409_and_audited(env, from_step, seq):
    _, c, _, tmp = env
    call = new(c)
    r = event(c, call, "timeout", from_step, seq)
    assert (r.status_code, r.json()["detail"]) == (409, "stale position")
    assert ("flow", "refused", "stale position") in [(a["action"], a["outcome"], a["reason"]) for a in audit_rows(tmp)]
    assert position(c, call)["step"] == "front"


def event_here(c, call, ev):
    pos = position(c, call)
    return c.post(url(call, "/flow/event"), json={"from_step": pos["step"], "seq": pos["seq"], "event": ev}, headers=w(call))


@pytest.mark.parametrize("ev", ["ok", "refused", "error"])
def test_the_worker_cannot_report_an_action_steps_outcome(env, ev):
    app, c, _, tmp = env
    call = new(c)
    to_lost_card(c, call)
    act(c, call, "request_freeze"); act(c, call, "confirm_freeze")
    stored = app.state.calls[call["call_id"]]
    before = (position(c, call), json.dumps(stored["flow"], sort_keys=True), stored["pending"]["confirmed_at"])
    assert before[0]["step"] == "freeze"
    r = event_here(c, call, ev)
    assert r.status_code == 403 and r.json()["detail"] == "not a worker event"
    assert (position(c, call), json.dumps(stored["flow"], sort_keys=True), stored["pending"]["confirmed_at"]) == before
    assert ("flow", "refused", "not a worker event") in [(a["action"], a["outcome"], a["reason"]) for a in audit_rows(tmp)]
    assert act(c, call, "freeze_card").json()["flow"]["step"] == "lost_card"  # the real run still works, once, and settles
    assert act(c, call, "freeze_card").status_code == 403


def test_ok_on_a_non_action_step_is_unchanged(env):
    _, c, _, _ = env
    call = new(c)
    to_lost_card(c, call)
    assert position(c, call)["type"] == "agent"
    assert event_here(c, call, "ok").status_code != 403


# POST /calls/{id}/flow/hold: the worker says its engine put the call on hold; call-state only records that it did

HOLD_CODES = ["graph_mismatch", "agent_mismatch", "event_refused", "transition_limit", "hold_limit"]


def hold(c, call, body, headers=None):
    return c.post(url(call, "/flow/hold"), json=body, headers=w(call) if headers is None else headers)


def hold_rows(tmp):
    return [a for a in audit_rows(tmp) if a["action"] == "flow" and a["outcome"] == "hold"]


@pytest.mark.parametrize("code", HOLD_CODES)
def test_a_hold_is_204_with_exactly_one_audit_row(env, code):
    app, c, _, tmp = env
    call = new(c)
    r = hold(c, call, {"reason": code})
    assert r.status_code == 204 and r.content == b""
    (row,) = hold_rows(tmp)
    assert row == {"ts": row["ts"], "call_id": call["call_id"], "customer_id": ref_of(app.state.bank, "C1001"), "action": "flow",
                   "outcome": "hold", "reason": code, "trace_id": None}  # no tracer in this fixture


@pytest.mark.parametrize("body", [{"reason": "PIN 4821"}, {"reason": ""}, {}, {"reason": "hold_limit", "x": 1}, None])
def test_an_unknown_code_or_a_bad_body_is_422_and_leaves_no_row(env, body):
    _, c, _, tmp = env
    call = new(c)
    r = hold(c, call, body)
    assert r.status_code == 422 and r.json() == {"detail": "invalid request"} and "4821" not in r.text
    assert hold_rows(tmp) == []


@pytest.mark.parametrize("hdr", [{}, {"Authorization": "Bearer wrong"}])
def test_hold_needs_the_worker_token(env, hdr):
    _, c, _, tmp = env
    call = new(c)
    assert hold(c, call, {"reason": "hold_limit"}, hdr).status_code == 403
    assert hold_rows(tmp) == []
    assert c.post("/calls/" + "0" * 32 + "/flow/hold", json={"reason": "hold_limit"}, headers=w(call)).status_code == 404


def test_hold_on_an_ended_call_is_409_with_no_row(env):
    _, c, _, tmp = env
    call = new(c)
    assert c.post(url(call, "/closed"), headers=w(call)).status_code == 200
    r = hold(c, call, {"reason": "hold_limit"})
    assert r.status_code == 409 and r.json()["detail"] == "call ended" and hold_rows(tmp) == []


def test_a_hold_changes_nothing(env):
    app, c, _, tmp = env
    call = new(c)
    to_lost_card(c, call)
    act(c, call, "request_freeze")
    stored = app.state.calls[call["call_id"]]
    before = (json.dumps(stored["flow"], sort_keys=True), json.dumps(stored["pending"], sort_keys=True), position(c, call))
    for _ in range(4):  # call-state does not enforce hold_limit: the engine does, and only reports it here
        assert hold(c, call, {"reason": "hold_limit"}).status_code == 204
    assert (json.dumps(stored["flow"], sort_keys=True), json.dumps(stored["pending"], sort_keys=True), position(c, call)) == before


@pytest.mark.slow  # a flood of requests
def test_repeated_holds_fold_into_few_rows_whose_suppressed_counts_add_up(env):  # replaces "N holds give N rows"
    _, c, clk, tmp = env
    one, two = new(c), new(c)
    for _ in range(1000):
        assert hold(c, one, {"reason": "hold_limit"}).status_code == 204  # a folded hold is still 204
    rows = hold_rows(tmp)
    assert len(rows) <= 3 and "suppressed" not in rows[0]
    hold(c, one, {"reason": "graph_mismatch"})  # another reason: its own row, at once
    hold(c, two, {"reason": "hold_limit"})  # another call folds on its own
    assert [(r["call_id"], r["reason"]) for r in hold_rows(tmp)[len(rows):]] == [
        (one["call_id"], "graph_mismatch"), (two["call_id"], "hold_limit")]
    clk.t += 61  # a later window: the next hold writes a row carrying the folded count
    hold(c, one, {"reason": "hold_limit"})
    mine = [r for r in hold_rows(tmp) if r["call_id"] == one["call_id"] and r["reason"] == "hold_limit"]
    assert len(mine) == 2 and mine[-1]["suppressed"] == 999 and sum(r.get("suppressed", 0) + 1 for r in mine) == 1001


def test_the_hold_reasons_are_exactly_these_five():
    from synapse.callstate.flowstate import HOLD_REASONS
    assert set(HOLD_REASONS) == {"graph_mismatch", "agent_mismatch", "event_refused", "transition_limit", "hold_limit"}
    assert len(HOLD_REASONS) == 5
