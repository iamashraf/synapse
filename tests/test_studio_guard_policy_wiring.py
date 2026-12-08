"""P3: a studio agent's policy and guardrail blocks run. The pinned record carries their bodies; call-state narrows
synapse.policy's allow with the active agent's policies (never the reverse); the worker adds the guardrail's checks."""
import copy
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from synapse.callmemory import CallMemory
from synapse.callstate.narrowing import narrow_pinned
from synapse.policy.agent_view import AgentView
from synapse.policy.model import CallFacts, Context, Decision
from synapse.studio import bundle
from synapse.studio.api import staff
from test_studio_agent import body
from test_studio_agents_wiring import AGENT, AgentWired, studio_flow, worker_headers
from test_studio_api_lifecycle import GUARD
from test_studio_wiring import LINE, pinned, start

GUARDRAIL = {**GUARD, "name": "g_cards", "extra_masks": ["email"], "max_reply_sentences": 1}


def policy(*constraints, agents=(AGENT,), flows=()):
    return {"name": "p_cards", "title": "Cards policy", "scope": {"agents": list(agents), "flows": list(flows)},
            "constraints": list(constraints)}


def wired(tmp_path, monkeypatch, pol):
    monkeypatch.setattr(staff, "TEST_ENABLED", True)
    monkeypatch.setenv("CALL_ALLOW_TEST_LINES", "1")
    w = AgentWired(tmp_path)
    w.live("guardrail", "g_cards", GUARDRAIL)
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


def test_worker_masks_the_guardrail_extras_and_caps_sentences(record):
    from synapse.workers.defined_agent import DefinedAgent, build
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
