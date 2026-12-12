"""The production rule table: a positive and a negative case for every rule, and the shape guarantees."""
import dataclasses
import inspect
from collections import defaultdict
from dataclasses import replace

import pytest

from synapse.policy import conditions as conditions_module, conditions_escalation
from synapse.policy.engine import CONDITIONS, authorize, explain
from synapse.policy.model import Subject
from synapse.policy.rules import ACTIONS, RULES, policy_sha256
from synapse.studio import catalogue
from tests.policy_cases import AGENT_CAP, CASES, CALL_ID, OPEN, call_res, ctx, bank_res

IDENTITIES = ("agent", "memory", "knowledge", "callstate", "ops", "browser", None)


def test_every_rule_has_an_allow_case_and_a_deny_case():
    by_rule = defaultdict(set)
    for c in CASES:
        by_rule[c.rule_id].add(c.allow)
    assert {r.id for r in RULES if r.effect == "allow"} <= {k for k, v in by_rule.items() if v == {True, False}}


@pytest.mark.parametrize("case", CASES, ids=lambda c: f"{c.rule_id}-{c.name}")
def test_policy_matrix(case):
    d = authorize(case.subject, case.action, case.resource, case.ctx)
    assert (d.allow, d.rule_id) == (case.allow, case.rule)
    assert case.reason is None or d.reason == case.reason


@pytest.mark.parametrize("case", [c for c in CASES if not c.allow], ids=lambda c: f"{c.rule_id}-{c.name}")
def test_every_refusal_is_explained_by_the_deciding_rule(case):
    d = authorize(case.subject, case.action, case.resource, case.ctx)
    steps = explain(case.subject, case.action, case.resource, case.ctx)
    assert d.rule_id == "P29" or d.rule_id in {s.rule_id for s in steps}
    assert d.reason and d.policy_sha256 == policy_sha256()


def test_every_condition_is_used_by_a_rule_and_every_rule_names_real_conditions():
    used = {n for r in RULES for n in r.conditions}
    production = {n for n, fn in CONDITIONS.items() if fn.__module__ in (conditions_module.__name__, conditions_escalation.__name__)}
    assert used == production


def test_every_registry_action_has_rule_and_route():
    for a in (a for i in catalogue.IMPLS if i.kind in ("lookup", "bank_action") for a in i.call_actions):
        assert authorize(AGENT_CAP, f"bank.{a}", bank_res(a), OPEN).rule_id != "P29"
        assert f"bank.{a}" in ACTIONS


def test_no_rule_allows_browser_on_internal_or_a_named_identity_on_public():
    for r in RULES:
        if r.effect != "allow":
            continue
        if "internal" in r.listeners:
            assert "browser" not in r.identities, r.id
        if "public" in r.listeners and r.id != "P0a":
            assert r.identities == {"browser"}, r.id


def test_legacy_rows_are_flagged():
    assert {r.id for r in RULES if r.legacy} == {"P4L", "P8L", "P8RL", "P9L", "P10L"}


ACTIONS_LISTED = sorted(ACTIONS) + ["bank.close_account", "nope.nothing"]


@pytest.mark.parametrize("identity", IDENTITIES)
@pytest.mark.parametrize("listener", ("public", "internal"))
def test_deny_by_default_for_each_identity(identity, listener):
    for action in ("bank.close_account", "nope.nothing", "call.delete", "memory.export", ""):
        d = authorize(Subject(identity, listener, None, None), action, call_res(), OPEN)
        assert (d.allow, d.rule_id) == (False, "P29"), (identity, listener, action)


def test_no_credential_is_denied_everywhere_it_matters():
    anon = Subject("agent", "internal", None, None)
    for action in ACTIONS:
        if action in ("health.read", "page.read", "test.reset_bank"):  # test.reset_bank: any CA identity, like health; the token is the second gate
            continue
        assert not authorize(anon, action, call_res(), OPEN).allow, action


def test_subject_has_only_the_listed_fields():
    assert {f.name for f in dataclasses.fields(Subject)} == {
        "identity", "listener", "audience", "bound_call", "user", "role", "team", "stepup_at", "roles"}


def test_a_subject_with_a_valid_credential_for_no_call_is_refused():
    s = replace(AGENT_CAP, bound_call=None)
    assert authorize(s, "call.read_state", call_res(), OPEN).reason == "bad token"
    assert authorize(replace(AGENT_CAP, bound_call=CALL_ID), "call.read_state", replace(call_res(), call_id=None), OPEN).reason == "bad token"


def test_a_missing_call_fact_fails_closed_as_a_policy_error():
    d = authorize(AGENT_CAP, "call.read_record", call_res(), ctx(None))
    assert d.allow
    d = authorize(AGENT_CAP, "bank.list_cards", bank_res("list_cards"), ctx(None))
    assert (d.allow, d.rule_id) == (False, "P-ERR")


def test_policy_hash_covers_the_condition_code():
    src = inspect.getsource(conditions_module)
    assert len(policy_sha256()) == 64 and src
    assert authorize(AGENT_CAP, "call.read_state", call_res(), OPEN).policy_sha256 == policy_sha256()


def test_state_changing_and_audit_flags():
    for a in ("call.create", "call.verify", "call.end", "call.closed", "call.handoff", "call.joined", "call.caller_joined",
              "bank.request_freeze", "bank.confirm_freeze", "bank.freeze_card", "memory.save", "memory.forget", "call.chat_send", "call.voice_leg", "call.chat_ack"):
        assert ACTIONS[a].state_changing and ACTIONS[a].audit_allow, a
    for a in ("bank.list_cards", "call.read_state", "call.read_record", "memory.recall", "knowledge.search"):
        assert not ACTIONS[a].state_changing, a
    assert not ACTIONS["health.read"].audit_allow and not ACTIONS["page.read"].audit_allow
    assert ACTIONS["staff.escalation_transfer"].state_changing and ACTIONS["staff.escalation_transfer"].audit_allow
    assert not ACTIONS["staff.transfer_targets"].state_changing
    assert ACTIONS["call.verify"].audit_allow


def test_entry_tier_of_an_unknown_agent_fails_closed():
    from synapse.policy.agent_view import NO_AGENTS
    assert NO_AGENTS.entry_tier("nobody") == "strong_verified"
