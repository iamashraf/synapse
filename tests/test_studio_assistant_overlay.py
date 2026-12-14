from dataclasses import replace

import pytest

from synapse.studio.activeset import Locked, builtin_activeset
from synapse.studio.assistant.overlay import draft_names, overlay_activeset, promote_order
from synapse.studio.blocks.common import dump, version_sha
from synapse.studio.blocks.tool import builtin_tooldefs

BASE = builtin_activeset()


def body(name="my_tool", **over):
    return {**dump(builtin_tooldefs()["list_cards"]), "name": name, **over}


def test_draft_tool_appears_in_overlay_marked_draft():
    b = body()
    lk, td = overlay_activeset(BASE, {("tool", "my_tool"): b}).tools["my_tool"]
    assert (lk.name, lk.version, lk.sha256) == ("my_tool", "draft", version_sha(b)) and td.name == "my_tool"


def test_overlay_does_not_mutate_base():
    overlay_activeset(BASE, {("tool", "my_tool"): body()})
    assert "my_tool" not in BASE.tools


def test_invalid_draft_body_is_skipped():
    assert "bad" not in overlay_activeset(BASE, {("tool", "bad"): {"name": "bad"}}).tools


def test_draft_shadows_live_object_of_same_name():
    b = body("list_cards", title="Shadow")
    lk, td = overlay_activeset(BASE, {("tool", "list_cards"): b}).tools["list_cards"]
    assert lk.version == "draft" and td.title == "Shadow"
    assert BASE.tools["list_cards"][0].version == "v000"


def test_draft_names_lists_only_draft_entries():
    ov = overlay_activeset(BASE, {("tool", "my_tool"): body()})
    assert draft_names(ov) == frozenset({("tool", "my_tool")})


AGENT = {
    "name": "card_replacement", "title": "Card replacement", "purpose": "Helps a caller replace a lost card.",
    "prompt": {"role": "You help a caller replace a lost card.", "style": "Calm and brief.", "tool_notes": {}},
    "grants": ["list_cards"], "entry_tier": "strong_verified", "limits": {"max_turns": 20}, "voice": {"speed": 1.0},
    "turn": {"min_delay_s": 0.5, "interruptions": True}, "model_role": "voice", "scenarios": []}
GUARDRAIL = {
    "name": "strict_bank", "title": "Strict bank", "screen": "strict", "verdict_gate": "all_actions",
    "extra_masks": ["email"], "blocked_topics": ["investment_advice"], "refusal": "out_of_scope_cards",
    "max_reply_sentences": 2, "escalate_on": ["caller_asks_for_person"],
    "knowledge": {"citations": "required", "max_passages": 3}}
POLICY = {"name": "no_freeze", "title": "No freeze", "scope": {"agents": [], "flows": []},
          "constraints": [{"kind": "deny", "action": "bank.request_freeze"}]}
TEMPLATE = {"name": "blk", "title": "A block", "kind": "choice_menu",
            "params": {"prompt_line": "GREETING", "options": {"card": ["my card", "lost card"], "other": ["something else"]},
                       "tries": 2, "timeout_s": 30}}
VALID = {"tool": body(), "guardrail": GUARDRAIL, "policy": POLICY, "agent": AGENT, "template": TEMPLATE}
ATTR = {"tool": "tools", "guardrail": "guardrails", "policy": "policies", "agent": "agents", "template": "templates"}


@pytest.mark.parametrize("kind", VALID)
def test_every_kind_overlays_a_valid_draft_and_skips_an_invalid_one(kind):
    valid = VALID[kind]
    ov = overlay_activeset(BASE, {(kind, valid["name"]): valid, (kind, "bad"): {"name": "bad"}})
    assert getattr(ov, ATTR[kind])[valid["name"]][0].version == "draft"
    assert "bad" not in getattr(ov, ATTR[kind])
    assert draft_names(ov) == frozenset({(kind, valid["name"])})


def test_promote_order_ranks_tool_before_agent_before_flow():
    items = [("flow", "f"), ("agent", "b"), ("tool", "z"), ("agent", "a"), ("guardrail", "g"), ("mystery", "m"), ("tool", "y")]
    assert promote_order(items) == [("tool", "y"), ("tool", "z"), ("guardrail", "g"), ("agent", "a"), ("agent", "b"), ("flow", "f"), ("mystery", "m")]


@pytest.mark.parametrize("kind", ATTR)
def test_every_kind_shadows_a_live_object_of_the_same_name_and_leaves_the_base_alone(kind):
    valid = VALID[kind]
    name = valid["name"]
    live_def = overlay_activeset(BASE, {(kind, name): valid})
    live_def = getattr(live_def, ATTR[kind])[name][1]
    live = replace(BASE, **{ATTR[kind]: {**getattr(BASE, ATTR[kind]), name: (Locked(name, "v001", "a" * 64), live_def)}})
    ov = getattr(overlay_activeset(live, {(kind, name): valid}), ATTR[kind])
    assert ov[name][0].version == "draft" and ov[name][0].name == name
    assert getattr(live, ATTR[kind])[name][0].version == "v001"
