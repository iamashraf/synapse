import pytest

from flow_fixtures import example_data
from synapse.studio.ops import Actor, Refused
from test_studio_assistant_staging import AGENT, TOOL, accepted, real  # noqa: F401

RAIL = {"name": "tight_rail", "title": "Tight", "screen": "strict", "verdict_gate": "all_actions", "extra_masks": ["email"],
        "blocked_topics": ["investment_advice"], "refusal": "out_of_scope_cards", "max_reply_sentences": 2,
        "escalate_on": ["caller_asks_for_person"], "knowledge": {"citations": "required", "max_passages": 3}}
POLICY = {"name": "night_rule", "title": "Night", "scope": {"agents": [], "flows": []},
          "constraints": [{"kind": "deny", "action": "bank.request_freeze"}]}
ADMIN = Actor("adm-0101", "admin", "browser", None)


def refusal(real, kind, name):
    with pytest.raises(Refused) as e:
        real.studio.submit(kind, name, expected_rev=1, subject=ADMIN)
    return {i.code: i.message for i in e.value.issues}


def test_submit_agent_with_unpromoted_tool_names_the_tool(real):
    ctx = real.ctx()
    accepted(real, ctx, "tool", "freeze_extra", TOOL)
    accepted(real, ctx, "agent", "draft_agent", AGENT)
    msg = refusal(real, "agent", "draft_agent")["grant_tool_unknown"]
    assert "tool 'freeze_extra' is not live" in msg and "promote it first" in msg


def test_submit_agent_with_unpromoted_guardrail_names_the_guardrail(real):
    ctx = real.ctx()
    accepted(real, ctx, "guardrail", "tight_rail", RAIL)
    accepted(real, ctx, "agent", "draft_agent", {**AGENT, "grants": ["list_cards"], "guardrail": "tight_rail"})
    msg = refusal(real, "agent", "draft_agent")["guardrail_unknown"]
    assert "guardrail 'tight_rail' is not live" in msg and "promote it first" in msg


def test_submit_agent_with_unpromoted_policy_names_the_policy(real):
    ctx = real.ctx()
    accepted(real, ctx, "policy", "night_rule", POLICY)
    accepted(real, ctx, "agent", "draft_agent", {**AGENT, "grants": ["list_cards"], "policies": ["night_rule"]})
    msg = refusal(real, "agent", "draft_agent")["policy_unknown"]
    assert "policy 'night_rule' is not live" in msg and "promote it first" in msg


def test_submit_flow_with_unpromoted_agent_names_the_agent(real):
    ctx = real.ctx()
    accepted(real, ctx, "tool", "freeze_extra", TOOL)
    accepted(real, ctx, "agent", "draft_agent", AGENT)
    flow = example_data()
    flow["steps"] = {"front": {**flow["steps"]["lost_card"], "agent": "draft_agent", "tools": ["list_cards"],
                               "on": {"timeout": "bye", "max_turns": "bye"}}, "bye": {"type": "end"}}
    flow["start"] = "front"
    accepted(real, ctx, "flow", "lost_card_flow", flow)
    msg = refusal(real, "flow", "lost_card_flow")["unknown_agent"]
    assert "agent 'draft_agent' is not live" in msg and "promote it first" in msg
