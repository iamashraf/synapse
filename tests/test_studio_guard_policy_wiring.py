"""P3: a studio agent's policy and guardrail blocks run. The pinned record carries their bodies; call-state narrows
synapse.policy's allow with the active agent's policies (never the reverse); the worker adds the guardrail's checks."""
import copy
import json
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from synapse.callmemory import CallMemory
from synapse.callstate.narrowing import narrow_pinned
from synapse.guard.floor import FLOOR, TOPICS
from synapse.policy.agent_view import AgentView
from synapse.policy.model import CallFacts, Context, Decision
from synapse.studio import bundle
from synapse.studio.api import staff
from test_callstate_staff_wiring import peer_client
from test_studio_agent import body
from test_studio_agents_wiring import AGENT, AgentWired, studio_flow, worker_headers
from test_studio_api_lifecycle import GUARD
from test_studio_wiring import LINE, pinned, start

GUARDRAIL = {**GUARD, "name": "g_cards", "extra_masks": ["email"], "max_reply_sentences": 1}


def policy(*constraints, agents=(AGENT,), flows=()):
    return {"name": "p_cards", "title": "Cards policy", "scope": {"agents": list(agents), "flows": list(flows)},
            "constraints": list(constraints)}


def wired(tmp_path, monkeypatch, pol, guard=GUARDRAIL):
    monkeypatch.setattr(staff, "TEST_ENABLED", True)
    monkeypatch.setenv("CALL_ALLOW_TEST_LINES", "1")
    w = AgentWired(tmp_path)
    w.live("guardrail", "g_cards", guard)
    for f in pol["scope"]["flows"]:  # the gate refuses a scope naming a flow that is not live
        w.live_flow(name=f)
    w.live("policy", "p_cards", pol)
    w.env.s.activeset = lambda: bundle.store_activeset(w.env.store)  # so the agent validates against them
    w.live("agent", AGENT, body(name=AGENT, guardrail="g_cards", policies=["p_cards"], knowledge_tags=[], routing=None))
    w.live_flow(studio_flow())
    w.live_binding()
    return w


def at_agent(w):
    """A verified call handed to the studio agent; returns (client, call id, worker headers)."""
    c = w.callstate()
    call = start(c, line=LINE, test=True).json()
    cid = call["call_id"]
    call["worker_token"] = w.app.state.calls[cid]["worker_token"]
    h = worker_headers(call)
    assert c.post(f"/calls/{cid}/caller_joined", json={"sid": "PA_first"}, headers=h).status_code == 200
    assert c.post(f"/calls/{cid}/verify", json={"customer_id": "C1001", "pin": "4821", "card_last4": "1111"},
                  headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    assert c.post(f"/calls/{cid}/handoff?flow=true", json={"to": AGENT}, headers=h).status_code == 200
    assert c.post(f"/calls/{cid}/joined?flow=true", json={"agent": AGENT}, headers=h).status_code == 200
    return c, cid, h


def rows(w):
    return [json.loads(x) for x in (w.tmp / "audit.jsonl").read_text().splitlines()]


def test_the_pin_carries_the_guardrail_and_policy_bodies(tmp_path, monkeypatch):
    w = wired(tmp_path, monkeypatch, policy({"kind": "deny", "action": "bank.get_balance"}))
    try:
        rec = pinned(w, start(w.callstate(), line=LINE, test=True))["studio"]["agents"][AGENT]
        assert rec["guardrail"]["extra_masks"] == ["email"]
        assert [p["name"] for p in rec["policies"]] == ["p_cards"]
    finally:
        w.env.store.close()


def test_a_policy_on_the_agent_denies_an_action_it_may_otherwise_run(tmp_path, monkeypatch):
    w = wired(tmp_path, monkeypatch, policy({"kind": "deny", "action": "bank.list_cards"}))
    try:
        c, cid, h = at_agent(w)
        r = c.post(f"/calls/{cid}/action/list_cards?flow=true", json={"card": "card-1"}, headers=h)
        assert r.status_code == 403 and r.json()["detail"] == "narrowed: not permitted"
        mine = [(x["outcome"], x.get("rule")) for x in rows(w) if x.get("action") == "list_cards"]
        assert mine == [("refused", "PN03")]  # the narrowed deny is the row; no allowed row before it
    finally:
        w.env.store.close()


def test_max_calls_allows_n_then_denies(tmp_path, monkeypatch):
    w = wired(tmp_path, monkeypatch, policy({"kind": "max_calls", "action": "bank.list_cards", "n": 1}))
    try:
        c, cid, h = at_agent(w)
        assert c.post(f"/calls/{cid}/action/list_cards?flow=true", json={"card": "card-1"}, headers=h).status_code == 200
        r = c.post(f"/calls/{cid}/action/list_cards?flow=true", json={"card": "card-1"}, headers=h)
        assert r.status_code == 403 and r.json()["detail"] == "narrowed: call limit"
    finally:
        w.env.store.close()


def test_a_policy_scoped_to_another_agent_or_flow_does_nothing(tmp_path, monkeypatch):
    w = wired(tmp_path, monkeypatch, policy({"kind": "deny", "action": "bank.list_cards"}, flows=("other_flow",)))
    try:
        c, cid, h = at_agent(w)
        assert c.post(f"/calls/{cid}/action/list_cards?flow=true", json={"card": "card-1"}, headers=h).status_code == 200
    finally:
        w.env.store.close()


# -- narrowing never allows

REC = {"definition": {}, "action_tiers": {"list_cards": "verified"},
       "policies": [policy({"kind": "deny", "action": "bank.list_cards"})]}


def ctx(rec=REC, active=AGENT, calls=None, flow="demo_flow"):
    facts = CallFacts("verified", "C1001", None, None, {}, CallMemory(active=active, tier="strong_verified"), False,
                      agents=AgentView({AGENT: rec}), flow=flow, calls_by_action=calls or {})
    return Context(now=0.0, wall=datetime(2026, 12, 7, 12, tzinfo=timezone.utc), call=facts)


def test_a_deny_stays_the_same_deny():
    base = Decision(False, "bank.list_cards", "P3", "not allowed", "sha")
    assert narrow_pinned(base, ctx()) is base


def test_an_allow_for_a_builtin_agent_or_no_studio_call_is_untouched():
    base = Decision(True, "bank.list_cards", "P3", "ok", "sha")
    assert narrow_pinned(base, ctx(active="front_door")) is base
    assert narrow_pinned(base, Context(now=0.0, wall=datetime.now(timezone.utc))) is base


def test_an_unreadable_pinned_policy_denies():
    bad = {**REC, "policies": [{"name": "p_cards", "constraints": "x"}]}
    with pytest.raises(ValueError):
        narrow_pinned(Decision(True, "bank.list_cards", "P3", "ok", "sha"), ctx(bad))


def test_the_decider_never_turns_a_deny_into_an_allow_and_fails_closed():
    from synapse.policy.service import Decider
    allow = Decision(True, "bank.list_cards", "P3", "ok", "sha")
    d = Decider("t", chain=None, strict_identity=False, narrow=lambda d, c: allow)
    assert d._narrowed(Decision(False, "bank.list_cards", "P3", "no", "sha"), None).allow is False
    boom = Decider("t", chain=None, strict_identity=False, narrow=lambda d, c: 1 / 0)
    got = boom._narrowed(allow, None)
    assert (got.allow, got.rule_id) == (False, "PN-ERR")


# -- the worker applies the guardrail

@pytest.fixture
def record(tmp_path, monkeypatch):
    w = wired(tmp_path, monkeypatch, policy({"kind": "deny", "action": "bank.get_balance"}))
    yield pinned(w, start(w.callstate(), line=LINE, test=True))["studio"]["agents"][AGENT]
    w.env.store.close()


def test_worker_masks_the_guardrail_extras_and_caps_sentences(record, monkeypatch):
    from synapse.workers.defined_agent import DefinedAgent, build
    monkeypatch.setattr(DefinedAgent, "session", property(lambda s: SimpleNamespace(userdata=SimpleNamespace())))  # the speech mask reads the call's policy
    agent = DefinedAgent(build(AGENT, record))
    assert agent.screen_level == "strict"
    checks = agent.make_checks()
    out = []
    for s in ("Write to ann@example.com today. ", "Then call us. "):
        pieces = [s]
        for check in checks:
            pieces = [o for p in pieces for o in check.push(p)]
        out += pieces
    assert len(out) == 1 and "ann@example.com" not in out[0]


@pytest.mark.parametrize("tamper", [
    lambda r: r.update(guardrail=None),
    lambda r: r["guardrail"].update(name="other"),
    lambda r: r["guardrail"].update(extra_masks=["no_such_mask"]),
])
def test_worker_refuses_a_tampered_guardrail(record, tamper):
    from synapse.workers.pinned import Refused, build
    bad = copy.deepcopy(record)
    tamper(bad)
    with pytest.raises(Refused) as e:
        build(AGENT, bad)
    assert e.value.code == "body_invalid"


def test_strict_screen_flags_a_turn_the_standard_screen_lets_through():
    from synapse.workers.common import guard_turn
    text = "see https://example.com/x"
    assert guard_turn(SimpleNamespace(text_content=text, content=None), None) is False
    assert guard_turn(SimpleNamespace(text_content=text, content=None), None, "strict") is True


# -- every guardrail field does something

def spoken(checks, *sentences):
    from synapse.workers.output import _finish, _push
    return [o for s in sentences for o in _push(checks, 0, s)] + _finish(checks)


def test_a_blocked_topic_is_replaced_by_the_refusal_line_and_ends_the_reply():
    from synapse.guard.profile import output_checks
    from synapse.guard.topics import REFUSAL_LINES
    p = replace(FLOOR, blocked_topics=frozenset({"investment_advice"}), refusal="cannot_advise")
    got = spoken(output_checks(p), "Your card is active. ", "You should buy shares. ", "Anything else? ")
    assert got == ["Your card is active. ", REFUSAL_LINES["cannot_advise"]]
    assert spoken(output_checks(FLOOR), "You should buy shares. ") == ["You should buy shares. "]


def test_no_fixed_knowledge_line_is_a_blocked_topic():
    from synapse.guard.topics import REFUSAL_LINES, hit
    from synapse.workers import lines
    fixed = (lines.ADVICE_DISCLOSURE, lines.PARTIAL_LINE, lines.HUMAN_OFFER, lines.REGULATED_OFFER, *REFUSAL_LINES.values())
    assert not [t for t in fixed if hit(t, TOPICS)]


class Engine:
    def __init__(self):
        self.asked = []

    def mode(self, call_id):
        return "active"

    def trigger(self, call_id, agent, *a, **kw):
        self.asked.append(agent)
        return SimpleNamespace(eid="e1", mode="ai", row="R1")


def guarded(tmp_path, monkeypatch, **guard):
    w = wired(tmp_path, monkeypatch, policy({"kind": "deny", "action": "bank.list_cards"}), {**GUARDRAIL, **guard})
    c, cid, h = at_agent(w)
    w.app.state.escalation = eng = Engine()
    return w, c, cid, h, eng


@pytest.mark.parametrize("escalate_on, asked", [(["tool_refused_twice"], [AGENT]), ([], [])])
def test_two_refused_tools_ask_for_a_person_only_when_chosen(tmp_path, monkeypatch, escalate_on, asked):
    w, c, cid, h, eng = guarded(tmp_path, monkeypatch, escalate_on=escalate_on)
    try:
        for n in (1, 2, 3):
            assert c.post(f"/calls/{cid}/action/list_cards?flow=true", json={"card": "card-1"}, headers=h).status_code == 403
            assert eng.asked == (asked if n > 1 else [])
    finally:
        w.env.store.close()


@pytest.mark.parametrize("escalate_on, asked", [(["sentiment_negative_twice"], [AGENT]), ([], [])])
def test_two_negative_sentiments_ask_for_a_person_only_when_chosen(tmp_path, monkeypatch, escalate_on, asked):
    w, c, cid, h, eng = guarded(tmp_path, monkeypatch, escalate_on=escalate_on)
    try:
        obs = peer_client(w.app, "observer")
        for turn, value in enumerate(("calm", "angry", "frustrated"), 1):
            assert obs.post(f"/calls/{cid}/signals", json={"turn": turn, "name": "sentiment", "value": value}).status_code == 200
        assert eng.asked == asked
    finally:
        w.env.store.close()


@pytest.mark.parametrize("gate, asked", [("every_turn", [AGENT]), ("all_actions", [])])
def test_every_turn_gate_sends_any_flag_to_a_person(tmp_path, monkeypatch, gate, asked):
    w, c, cid, h, eng = guarded(tmp_path, monkeypatch, verdict_gate=gate)
    try:
        assert c.post(f"/calls/{cid}/guard_flag", json={"kind": "other"}, headers=h).status_code == 204
        assert eng.asked == asked
    finally:
        w.env.store.close()


@pytest.mark.parametrize("gate, left", [("state_changing", ["end_call", "get_balance", "request_human"]),
                                        ("all_actions", ["end_call", "request_human"])])
def test_a_locked_call_loses_every_tool_above_the_state_changing_gate(gate, left):
    from synapse.workers.base import gated_tools
    tools = [SimpleNamespace(id=n) for n in ("end_call", "get_balance", "request_human")]
    assert [t.id for t in gated_tools(tools, gate, locked=True)] == left
    assert len(gated_tools(tools, gate, locked=False)) == 3


def test_the_worker_takes_the_gate_from_the_pin(record):
    from synapse.workers.defined_agent import DefinedAgent, build
    assert DefinedAgent(build(AGENT, record)).verdict_gate == record["guardrail"]["verdict_gate"] == "all_actions"


def test_an_unreadable_pinned_guardrail_still_locks_and_asks_for_a_person(tmp_path, monkeypatch):
    w, c, cid, h, eng = guarded(tmp_path, monkeypatch, verdict_gate="state_changing")
    try:
        w.app.state.calls[cid]["flow"]["studio"]["agents"][AGENT]["guardrail"] = {"name": "x"}
        assert c.post(f"/calls/{cid}/guard_flag", json={"kind": "other"}, headers=h).status_code == 204
        assert w.app.state.calls[cid]["guard_locked"] and eng.asked == [AGENT]
    finally:
        w.env.store.close()


def test_a_policy_scoped_to_no_active_agent_is_dropped_with_a_reason(caplog):
    typo = {**REC, "policies": [policy({"kind": "deny", "action": "bank.list_cards"}, agents=("lost_crad",))]}
    base = Decision(True, "bank.list_cards", "P3", "ok", "sha")
    with caplog.at_level("WARNING"):
        assert narrow_pinned(base, ctx(typo)) is base
    assert "p_cards dropped" in caplog.text
