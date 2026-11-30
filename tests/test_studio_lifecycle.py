import json
import copy
import itertools

import pytest

from synapse.studio import lifecycle
from synapse.studio.lifecycle import ALLOWED, OPS, can, risk_of
from synapse.studio.store import KINDS, STATES

@pytest.fixture(autouse=True)
def _tightened_risk_table(tmp_path, monkeypatch):
    """The shipped table is single-person (all R0, ADR 0156 amendment). These tests cover the tightened path: the table an
    operator gets by setting the caller-facing types back to R1."""
    from synapse.studio import lifecycle
    t = {k: "R1" for k in ("agent.new", "agent.edit", "agent.after_disable", "tool.edit", "tool.after_disable", "guardrail.edit",
                           "guardrail.after_disable", "policy.edit", "policy.after_disable", "binding.bind", "binding.rebind")}
    t.update({k: "R0" for k in ("flow.new", "flow.edit", "flow.after_disable", "rollback")})
    p = tmp_path / "tight_risk_table.json"
    p.write_text(json.dumps(t))
    monkeypatch.setattr(lifecycle, "RISK_TABLE_PATH", p)


def test_allowed_pairs_exactly():
    assert dict(ALLOWED) == {
        ("candidate", "active"): ("activate",),
        ("candidate", "rejected"): ("reject",),
        ("active", "retired"): ("supersede", "retire"),
    }
    assert {(a, b) for a, b in itertools.product(STATES, STATES) if can(a, b)} == set(ALLOWED)


def test_candidate_cannot_go_to_retired():
    assert not can("candidate", "retired")


def test_rejected_is_terminal():
    assert not any(can("rejected", s) for s in STATES)


AGENT = {"title": "t", "purpose": "p", "grants": ["a", "b"], "knowledge_tags": ["x"], "entry_tier": "unverified",
         "guardrail": "g", "policies": ["p1"], "menu": "m"}
TOOL = {"impl": "i", "min_tier": "voice_verified", "max_calls": 3, "title": "t"}
GUARD = {"title": "t", "screen": "strict", "verdict_gate": "all_actions", "extra_masks": ["m1", "m2"],
         "blocked_topics": ["t1"], "escalate_on": ["e1"], "max_reply_sentences": 3}
POL = {"title": "t", "scope": {"agents": []}, "constraints": [{"kind": "deny", "action": "x"},
                                                              {"kind": "max_calls", "action": "y", "n": 2}]}
FLOW = {"title": "t", "start": "s1", "steps": [{"id": "s1"}], "locks": {"a": "h"}, "layout": {"s1": [0, 0]}}


def mod(body, **kw):
    b = copy.deepcopy(body)
    b.update(kw)
    return b


def test_risk_new_agent_is_r1():
    assert risk_of("agent", None, AGENT) == "R1"


def test_risk_new_flow_is_r0():  # owner 2026-11-29: flows are deterministic and tested, one admin
    assert risk_of("flow", None, FLOW) == "R0"


def test_risk_wording_only_is_r0():
    assert risk_of("agent", AGENT, mod(AGENT, title="new", purpose="q", menu="n")) == "R0"
    assert risk_of("flow", FLOW, mod(FLOW, title="n", layout={"s1": [5, 5]})) == "R0"
    assert risk_of("tool", TOOL, mod(TOOL, title="n")) == "R0"


@pytest.mark.parametrize("field,val", [("knowledge_tags", ["x", "y"]), ("entry_tier", "voice_verified"),
                                       ("guardrail", "g2"), ("policies", [])])
def test_risk_agent_field_changes_are_r1(field, val):
    assert risk_of("agent", AGENT, mod(AGENT, **{field: val})) == "R1"


def test_risk_new_grant_is_r1():
    assert risk_of("agent", AGENT, mod(AGENT, grants=["a", "b", "c"])) == "R1"


def test_risk_removed_grant_is_r1():
    assert risk_of("agent", AGENT, mod(AGENT, grants=["a"])) == "R1"


def test_risk_tool_rules():
    assert risk_of("tool", TOOL, mod(TOOL, impl="j")) == "R1"
    assert risk_of("tool", TOOL, mod(TOOL, min_tier="unverified")) == "R1"
    assert risk_of("tool", TOOL, mod(TOOL, min_tier="strong_verified")) == "R0"
    assert risk_of("tool", TOOL, mod(TOOL, max_calls=4)) == "R1"
    assert risk_of("tool", TOOL, mod(TOOL, max_calls=2)) == "R0"
    assert risk_of("tool", TOOL, mod(TOOL, max_calls=None)) == "R1"
    assert risk_of("tool", mod(TOOL, max_calls=None), TOOL) == "R0"


def test_risk_guardrail_tightening_is_r0_loosening_is_r1():
    assert risk_of("guardrail", GUARD, mod(GUARD, max_reply_sentences=2)) == "R0"
    assert risk_of("guardrail", GUARD, mod(GUARD, extra_masks=["m1", "m2", "m3"], blocked_topics=["t1", "t2"],
                                           escalate_on=["e1", "e2"], verdict_gate="every_turn")) == "R0"
    loosen = [dict(screen="standard"), dict(verdict_gate="state_changing"), dict(extra_masks=["m1"]),
              dict(blocked_topics=[]), dict(escalate_on=[]), dict(max_reply_sentences=4)]
    for change in loosen:
        assert risk_of("guardrail", GUARD, mod(GUARD, **change)) == "R1", change


def test_risk_policy_removal_is_r1_addition_is_r0():
    c = POL["constraints"]
    assert risk_of("policy", POL, mod(POL, constraints=c[:1])) == "R1"
    assert risk_of("policy", POL, mod(POL, constraints=[*c, {"kind": "deny", "action": "z"}])) == "R0"
    assert risk_of("policy", POL, mod(POL, constraints=[c[0], {"kind": "max_calls", "action": "y", "n": 9}])) == "R1"
    assert risk_of("policy", POL, mod(POL, title="n", constraints=list(reversed(c)))) == "R0"


def test_risk_flow_change_is_r0():
    assert risk_of("flow", FLOW, mod(FLOW, start="s2")) == "R0"
    assert risk_of("flow", FLOW, mod(FLOW, steps=[{"id": "s1"}, {"id": "s2"}])) == "R0"
    assert risk_of("flow", FLOW, mod(FLOW, locks={"a": "h2"})) == "R0"


def test_the_table_decides_and_an_edit_applies_without_code_changes(tmp_path, monkeypatch):
    t = tmp_path / "t.json"
    monkeypatch.setattr(lifecycle, "RISK_TABLE_PATH", t)
    t.write_text('{"flow.new": "R1", "flow.edit": "R0", "agent.new": "R0"}')
    assert risk_of("flow", None, FLOW) == "R1" and risk_of("agent", None, AGENT) == "R0"
    assert risk_of("flow", FLOW, mod(FLOW, start="s2")) == "R0"
    assert risk_of("guardrail", GUARD, mod(GUARD, screen="standard")) == "R1"  # a missing key is R1
    assert risk_of("guardrail", GUARD, mod(GUARD, title="n")) == "R0"  # no gated change is R0 whatever the table says


@pytest.mark.parametrize("text", ["not json", "[]", '{"flow.new": "R2", "flow.edit": 0}', ""])
def test_a_broken_table_never_loosens(tmp_path, monkeypatch, text):
    t = tmp_path / "t.json"
    t.write_text(text)
    monkeypatch.setattr(lifecycle, "RISK_TABLE_PATH", t)
    assert risk_of("flow", None, FLOW) == "R1" and risk_of("flow", FLOW, mod(FLOW, start="s2")) == "R1"
    monkeypatch.setattr(lifecycle, "RISK_TABLE_PATH", tmp_path / "missing.json")
    assert risk_of("agent", None, AGENT) == "R1"


def test_shipped_table_is_single_person_for_every_change_type():
    shipped = json.loads(lifecycle.Path(lifecycle.__file__).with_name("risk_table.json").read_text())
    shipped.pop("_help")
    assert set(shipped.values()) == {"R0"} and len(shipped) == 15


def test_a_missing_key_still_fails_closed(tmp_path, monkeypatch):  # the interface stays so the table can be tightened later
    t = tmp_path / "t.json"
    t.write_text('{"agent.new": "R0"}')
    monkeypatch.setattr(lifecycle, "RISK_TABLE_PATH", t)
    assert risk_of("agent", None, AGENT) == "R0" and risk_of("tool", TOOL, mod(TOOL, impl="j")) == "R1"


@pytest.mark.parametrize("kind,body", [("agent", AGENT), ("flow", FLOW), ("tool", TOOL), ("guardrail", GUARD),
                                       ("policy", POL), ("binding", {})])
def test_risk_retire_and_disable_are_r0(kind, body):
    for op in ("retire", "disable"):
        assert risk_of(kind, None, body, op=op) == "R0"
        assert risk_of(kind, body, {}, op=op) == "R0"


def test_risk_binding_bind_rebind_r1_unbind_r0():
    b = {"a": 1}
    assert risk_of("binding", None, b, op="bind") == "R1"
    assert risk_of("binding", b, b, op="rebind") == "R1"
    assert risk_of("binding", b, b, op="unbind") == "R0"


def test_template_is_always_r0():
    assert risk_of("template", None, {"x": 1}) == "R0"
    assert risk_of("template", {"x": 1}, {"x": 2}) == "R0"


def test_risk_is_pure():
    p, b = copy.deepcopy(AGENT), copy.deepcopy(AGENT)
    risk_of("agent", p, b)
    assert p == AGENT and b == AGENT and risk_of("agent", p, b) == risk_of("agent", p, b)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("op", OPS)
def test_every_kind_and_op_has_an_answer(kind, op):
    for parent, body in ((None, {}), ({}, {}), (AGENT, FLOW), (TOOL, {"max_calls": "x"})):
        assert risk_of(kind, parent, body, op=op) in ("R0", "R1")
