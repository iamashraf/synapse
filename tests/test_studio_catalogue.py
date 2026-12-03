import dataclasses
import inspect
import re

import pytest
from livekit.agents.llm import is_function_tool

from synapse import specialists
from synapse.flow.catalogue import DEFAULT
from synapse.policy.rules import ACTIONS
from synapse.studio import catalogue as cat
from synapse.studio.blocks import common
from synapse.workers.front_door import FrontDoor
from synapse.workers.knowledge import KnowledgeAgent
from synapse.workers.lost_card import LostCard


def test_every_impl_is_complete():
    assert cat.check_complete() == [] and cat.check_complete(cat.FRONT_DOOR) == []
    for i in cat.IMPLS + cat.FRONT_DOOR:
        assert i.kind == "session" or i.policy_rows
        assert i.attack_tags and i.frozen_blocks
        assert re.fullmatch(r"[a-z_.]+:[a-z_]+", i.factory)
        assert i.entry_action is None or i.entry_action in i.call_actions
        if i.state_changing:
            assert i.confirm and any(cat.get(c).kind == "lookup" for c in i.companions)


def test_incomplete_entry_fails_check_complete():
    bad = dataclasses.replace(cat.get("request_freeze"), confirm=None, policy_rows=())
    problems = " ".join(cat.check_complete([bad]))
    assert "confirm" in problems and "policy_rows" in problems


def test_state_changing_is_derived_not_set(monkeypatch):
    assert "state_changing" not in {f.name for f in dataclasses.fields(cat.Impl)}
    assert cat.get("request_freeze").state_changing and not cat.get("list_cards").state_changing
    monkeypatch.setattr(specialists, "READ_ONLY", specialists.READ_ONLY | cat.get("request_freeze").call_actions)
    assert not cat.get("request_freeze").state_changing


def _tools(cls):
    return {n for n, _ in inspect.getmembers(cls, is_function_tool)} - {"transfer"}


NOT_OFFERED = {"open_dispute"}  # still PLANNED in the studio; call-state refuses it, so the model is not given the tool


def test_catalogue_equals_agent_tools():
    # planned tools are agent tools the studio names but cannot grant, so they sit on the catalogue side of the equality
    assert _tools(FrontDoor) | _tools(LostCard) | _tools(KnowledgeAgent) == {i.id for i in cat.IMPLS + cat.FRONT_DOOR} | (cat.PLANNED - NOT_OFFERED)


def test_catalogue_actions_equal_4b_catalogue():
    for i in cat.IMPLS + cat.FRONT_DOOR:
        assert i.call_actions == DEFAULT.tool(i.id).call_actions


def test_policy_rows_exist_in_policy_library():
    for i in cat.IMPLS + cat.FRONT_DOOR:
        assert set(i.policy_rows) <= set(ACTIONS)


def test_planned_ids_not_grantable():
    assert cat.PLANNED == {"open_dispute"}
    assert all(cat.get(p) is None for p in cat.PLANNED)
    assert not cat.PLANNED & cat.ALL_TOOL_NAMES


def test_front_door_tools_are_catalogued_but_no_admin_can_grant_one():
    from synapse.studio.blocks.tool import ToolConfig, ToolDef, builtin_tooldefs, check_grants, validate_tool
    ids = {i.id for i in cat.FRONT_DOOR}
    assert ids == {"verify_caller", "forget_me"} and not ids & cat.ALL_TOOL_NAMES and not ids & set(builtin_tooldefs())
    assert all(cat.get(n) is None for n in ids)
    for n in ids:  # no tool block can use the impl, take the name, or be granted under it
        own = ToolDef(name="caller_check", impl=n, title="t", config=ToolConfig(min_tier="strong_verified", max_calls=1))
        assert [i.code for i in validate_tool(own)] == ["impl_unknown"]
        named = ToolDef(name=n, impl="list_cards", title="t", config=ToolConfig(min_tier="strong_verified", max_calls=1))
        assert [i.code for i in validate_tool(named)] == ["name_is_other_impl"]
        assert [i.code for i in check_grants("strong_verified", builtin_tooldefs(), [n])] == ["tool_unknown"]
    from test_studio_agent import body as agent_body
    from synapse.studio.activeset import builtin_activeset
    from synapse.studio.service import VALIDATORS
    for n in ids:  # the path an admin's draft takes: the studio's own validators
        tool = {"name": "caller_check", "impl": n, "title": "t", "config": {"min_tier": "strong_verified", "max_calls": 1}}
        assert [i.code for i in VALIDATORS["tool"](tool, builtin_activeset())] == ["impl_unknown"]
        got = {i.code for i in VALIDATORS["agent"](agent_body(grants=["list_cards", n]), builtin_activeset())}
        assert "grant_tool_unknown" in got
    moved = tuple(dataclasses.replace(i, max_calls=i.max_calls + 1) for i in cat.FRONT_DOOR)
    assert cat.catalogue_sha(cat.IMPLS + moved) != cat.CATALOGUE_SHA == cat.catalogue_sha(cat.IMPLS + cat.FRONT_DOOR)


def test_catalogue_sha_is_stable_and_changes_with_a_field():
    a = cat.catalogue_sha(cat.IMPLS + cat.FRONT_DOOR)
    assert a == cat.CATALOGUE_SHA == cat.catalogue_sha(reversed(cat.IMPLS + cat.FRONT_DOOR))
    other = tuple(dataclasses.replace(i, max_calls=i.max_calls + 1) if i.id == "list_cards" else i for i in cat.IMPLS + cat.FRONT_DOOR)
    moved = tuple(dataclasses.replace(i, factory="a.b:c") if i.id == "list_cards" else i for i in cat.IMPLS + cat.FRONT_DOOR)
    assert cat.catalogue_sha(other) != a
    assert cat.catalogue_sha(moved) == a  # the factory string is not part of the sha


def test_tool_names_registered_with_text_screen():
    assert [i.code for i in common.check_text("use request_freeze now", "p", max_len=100)] == ["unknown_tool_name"]
    assert common.check_text("use request_freeze now", "p", allowed_tools=frozenset({"request_freeze"}), max_len=100) == []


def test_min_tier_comes_from_the_one_table():
    for i in cat.IMPLS:
        key = "memory.recall" if i.id == "recall_memory" else i.entry_action
        if key in specialists.MIN_TIER and i.id != "request_freeze":  # studio stays at strong: the voice block step is a flag, not authoring
            assert i.min_tier == specialists.MIN_TIER[key][0], i.id
    assert cat.get("recall_memory").min_tier == "strong_verified"
