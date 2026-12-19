import dataclasses
import re

import pytest

import seeded
from synapse import tiers
from synapse.flow.catalogue import DEFAULT
from synapse.policy.rules import ACTIONS
from synapse.studio import catalogue as cat
from synapse.studio.blocks import common


def test_every_impl_is_complete():
    assert cat.check_complete() == []
    for i in cat.IMPLS:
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
    monkeypatch.setattr(cat, "READ_ONLY", cat.READ_ONLY | cat.get("request_freeze").call_actions)
    assert not cat.get("request_freeze").state_changing


NOT_OFFERED: set[str] = set()


def test_catalogue_equals_agent_tools():
    assert {g for n in ("front_door", "lost_card", "products_loans") for g in seeded.activeset().agents[n][1].grants} == {i.id for i in cat.IMPLS} | (cat.PLANNED - NOT_OFFERED)


def test_catalogue_actions_equal_4b_catalogue():
    for i in cat.IMPLS:
        assert i.call_actions == DEFAULT.tool(i.id).call_actions


def test_policy_rows_exist_in_policy_library():
    for i in cat.IMPLS:
        assert set(i.policy_rows) <= set(ACTIONS)


def test_planned_ids_not_grantable():
    assert cat.PLANNED == set()
    assert cat.get("open_dispute") is not None and "open_dispute" in cat.ALL_TOOL_NAMES
    assert all(cat.get(p) is None for p in cat.PLANNED)
    assert not cat.PLANNED & cat.ALL_TOOL_NAMES


def test_verify_and_forget_are_grantable_impls_with_real_factory_paths():
    from synapse.studio.blocks.tool import ToolConfig, ToolDef, builtin_tooldefs, check_grants, validate_tool
    for n, module in (("verify_caller", "verify"), ("forget_me", "forget")):
        i = cat.get(n)
        assert i is not None and n in cat.ALL_TOOL_NAMES and n in builtin_tooldefs()
        assert i.factory == f"synapse.workers.tools.{module}:make_{n}" and not i.state_changing
        named = ToolDef(name=n, impl="list_cards", title="t", config=ToolConfig(min_tier="strong_verified", max_calls=1))
        assert [x.code for x in validate_tool(named)] == ["name_is_other_impl"]
        assert check_grants("unverified", builtin_tooldefs(), [n]) == []
    assert all(re.fullmatch(r"synapse\.workers\.tools\.[a-z_]+:make_" + i.id, i.factory) for i in cat.IMPLS)
    assert cat.get("search_knowledge").frozen_blocks[-1] == "cite_passages"
    assert not hasattr(cat, "FRONT_DOOR") and not hasattr(cat, "FRONT_DOOR_NAMES")


def test_catalogue_sha_is_stable_and_changes_with_a_field():
    a = cat.catalogue_sha(cat.IMPLS)
    assert a == cat.CATALOGUE_SHA == cat.catalogue_sha(reversed(cat.IMPLS))
    other = tuple(dataclasses.replace(i, max_calls=i.max_calls + 1) if i.id == "list_cards" else i for i in cat.IMPLS)
    moved = tuple(dataclasses.replace(i, factory="a.b:c") if i.id == "list_cards" else i for i in cat.IMPLS)
    assert cat.catalogue_sha(other) != a
    assert cat.catalogue_sha(moved) == a


def test_catalogue_sha_moves_with_a_frozen_block_text_not_its_order():
    a = cat.catalogue_sha(cat.IMPLS)
    lib = dict(cat.FROZEN_LIBRARY)
    assert cat.catalogue_sha(cat.IMPLS, dict(reversed(lib.items()))) == a
    assert cat.catalogue_sha(cat.IMPLS, {**lib, "no_pin_aloud": lib["no_pin_aloud"] + " "}) != a


def test_tool_names_registered_with_text_screen():
    assert [i.code for i in common.check_text("use request_freeze now", "p", max_len=100)] == ["unknown_tool_name"]
    assert common.check_text("use request_freeze now", "p", allowed_tools=frozenset({"request_freeze"}), max_len=100) == []


def test_min_tier_comes_from_the_one_table():
    for i in cat.IMPLS:
        key = "memory.recall" if i.id == "recall_memory" else i.entry_action
        if key in tiers.MIN_TIER and i.id != "request_freeze":
            assert i.min_tier == tiers.MIN_TIER[key][0], i.id
    assert cat.get("recall_memory").min_tier == "strong_verified"


def test_the_turn_ending_tools_come_from_the_catalogue_and_do_not_move_its_sha():
    from dataclasses import replace
    from synapse.studio import agent_eval
    assert agent_eval.ENDS_TURN == ("transfer", "end_call", "request_human", "request_freeze", "order_replacement_card")
    assert cat.catalogue_sha(replace(i, ends_turn=not i.ends_turn) for i in cat.IMPLS) == cat.CATALOGUE_SHA
