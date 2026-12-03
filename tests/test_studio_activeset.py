from dataclasses import replace

import pytest
from flow_fixtures import mutate

from synapse.flow.catalogue import DEFAULT
from synapse.flow.validate import validate_policy
from synapse.guard.floor import FLOOR_SHA256
from synapse.studio import activeset as A
from synapse.studio.blocks.agent import AgentDef
from synapse.studio.blocks.common import sha256_of
from synapse.studio.catalogue import CATALOGUE_SHA, IMPLS
from synapse.studio.blocks.guardrail import GuardrailDef
from synapse.studio.blocks.policy import Constraint, PolicyDef, PolicyScope
from test_studio_agent import body


def agent(**kw):
    return AgentDef(**body(**kw))


def guardrail():
    return GuardrailDef(name="g_one", title="g", screen="strict", verdict_gate="every_turn", extra_masks=[],
                        blocked_topics=[], refusal="decline_topic", max_reply_sentences=2, escalate_on=[],
                        knowledge={"citations": "required", "max_passages": 3})


def policy():
    return PolicyDef(name="p_one", title="p", scope=PolicyScope(), constraints=[Constraint(kind="deny", action="bank.request_freeze")])


def locked(name, d):
    return A.Locked(name, "v001", sha256_of(d))


def full(**kw):
    b = A.builtin_activeset()
    a, g, p = agent(), guardrail(), policy()
    return replace(b, agents={"card_replacement": (locked("card_replacement", a), a)},
                   guardrails={"g_one": (locked("g_one", g), g)}, policies={"p_one": (locked("p_one", p), p)},
                   tags=frozenset({"cards"}), queues=frozenset({"cards_q"}), **kw)


def test_builtin_activeset_has_one_tooldef_per_impl():
    b = A.builtin_activeset()
    assert set(b.tools) == {i.id for i in IMPLS} and not b.agents and not b.agent_names()
    assert (b.catalogue_sha256, b.floor_sha256) == (CATALOGUE_SHA, FLOOR_SHA256)


def test_builtin_catalogue_equals_the_4b_default():
    cat = A.builtin_activeset().to_flow_catalogue()
    assert {t.name: (t.agents, t.call_actions) for t in cat.tools} == {t.name: (t.agents, t.call_actions) for t in DEFAULT.tools}
    assert cat.line_ids == DEFAULT.line_ids and cat.runnable_actions == DEFAULT.runnable_actions and cat.built == DEFAULT.built


def test_every_shipped_flow_version_checks_the_same_in_the_studio_as_in_4b():
    """Call-state's studio check gives every committed flow version the issues 4b's default gives it, and passes every
    active or bound one. One version fails: retired, unbound main_line v002 names open_dispute, a tool 4b never had. It is
    not exempt: bound, the studio's binding check refuses it and the reader would drop its line."""
    import json
    from flow_registry_fixtures import head_flows
    from synapse.callstate.studiosnap import flow_check
    from synapse.flow import loader
    from synapse.flow.validate import validate
    from synapse.prompts.registry import PROMPTS_ROOT
    root = head_flows()
    reg = json.loads((root / "registry.json").read_text())["flows"]
    serving = {(n, v) for n, e in reg.items() for v, x in e["versions"].items() if x["state"] == "active"}
    serving |= {(x["flow"], x["version"]) for x in json.loads((root / "entrypoints.json").read_text())["lines"].values()}
    check, aset = flow_check(PROMPTS_ROOT), A.builtin_activeset()
    paths = sorted(root.glob("*/v*.yaml"))
    assert len(paths) >= 16 and len(serving) >= 9
    failing = {}
    for p in paths:
        doc = loader.load_text(p.read_text(), fmt="yaml")
        got = set(check(json.loads(loader.canonical(doc)), aset))
        assert got == set(validate(doc, DEFAULT, prompts_root=PROMPTS_ROOT).issues), p
        if got:
            failing[(p.parent.name, p.stem)] = {(i.code, i.message) for i in got}
    assert failing == {("main_line", "v002"): {("unknown_tool", "tool open_dispute is not in the catalogue")}}
    assert reg["main_line"]["versions"]["v002"]["state"] == "retired" and ("main_line", "v002") not in serving

def test_flow_catalogue_accepted_by_unchanged_4b_validate_policy():
    s = full()
    cat = s.to_flow_catalogue()
    assert cat.tool("list_cards").agents == {"lost_card", "card_replacement"}  # the studio agent grants it
    assert validate_policy(mutate(), cat) == []


def test_flow_catalogue_state_changing_is_derived():
    cat = A.builtin_activeset().to_flow_catalogue()
    assert cat.tool("request_freeze").state_changing and not cat.tool("list_cards").state_changing


def test_directory_has_every_block_name():
    d = full().directory()
    assert set(d.tools) == {i.id for i in IMPLS} and d.guardrails == {"g_one"} and d.policies == {"p_one"}
    assert set(d.agents) == {"card_replacement"} and d.tags == {"cards"} and d.queues == {"cards_q"}


@pytest.mark.parametrize("kind", ["tools", "guardrails", "policies", "agents"])
def test_active_set_hash_changes_with_any_block(kind):
    s = full()
    name = next(iter(getattr(s, kind)))
    lk, d = getattr(s, kind)[name]
    changed = replace(s, **{kind: {**getattr(s, kind), name: (replace(lk, sha256="0" * 64), d)}})
    assert changed.sha256 != s.sha256
    assert replace(s, **{kind: {**getattr(s, kind), name: (replace(lk, version="v002"), d)}}).sha256 != s.sha256


def test_active_set_hash_changes_with_catalogue_floor_or_packs_hash():
    s = full()
    assert len({s.sha256, *(replace(s, **{f: "0" * 64}).sha256 for f in ("catalogue_sha256", "floor_sha256", "packs_sha256"))}) == 4
    assert replace(s, tags=frozenset()).sha256 != s.sha256


def test_lock_includes_tools_guardrail_and_policies_of_the_agent():
    s = full()
    lk = s.lock(["card_replacement"])
    assert set(lk) == {"agent:card_replacement", "tool:list_cards", "tool:request_freeze", "guardrail:g_one", "policy:p_one"}
    assert lk["tool:list_cards"] == s.tools["list_cards"][0]


def test_lock_unknown_agent_refused():
    with pytest.raises(ValueError):
        full().lock(["lost_card"])


def test_freeze_card_runs_in_an_action_step_but_never_in_a_lookup():
    from synapse.studio.blocks.template import TemplateDef, validate_template
    cat = A.builtin_activeset().to_flow_catalogue()
    assert "freeze_card" in cat.runnable_actions  # an action step may freeze (flow validate still demands a confirmed yes)
    look = TemplateDef(name="blk", title="A block", kind="lookup_then", params={"action": "freeze_card", "timeout_s": 20})
    assert "action_not_runnable" in {i.code for i in validate_template(look, cat)}
    ok = TemplateDef(name="blk", title="A block", kind="lookup_then", params={"action": "list_cards", "timeout_s": 20})
    assert validate_template(ok, cat) == []
