"""Tiers by action: the table names no agent, and the read-only and bank sets come from the closed catalogue."""
import pytest

from synapse import tiers
from synapse.policy.rules import BANK
from synapse.studio import catalogue


def _actions(*impl_ids: str) -> frozenset[str]:
    return frozenset().union(*(catalogue.get(i).call_actions for i in impl_ids))


@pytest.mark.parametrize("declared", tiers.TIERS)
def test_entry_tier_is_the_declared_tier_with_the_voice_block_off(monkeypatch, declared):
    monkeypatch.delenv("SYNAPSE_VOICE_ENROL", raising=False)
    assert tiers.entry_tier(declared, _actions("request_freeze", "list_cards")) == declared


def test_the_voice_block_lowers_entry_only_for_a_block_action(monkeypatch):
    monkeypatch.setenv("SYNAPSE_VOICE_ENROL", "1")
    assert tiers.entry_tier("strong_verified", _actions("request_freeze", "list_cards")) == "voice_verified"
    assert tiers.entry_tier("strong_verified", _actions("check_balance")) == "strong_verified"
    assert tiers.entry_tier("unverified", _actions("request_freeze")) == "unverified"  # only ever lowers


def test_the_action_tier_is_the_stricter_of_the_table_and_the_tool(monkeypatch):
    monkeypatch.setenv("SYNAPSE_VOICE_ENROL", "1")
    assert tiers.action_tier("list_cards", "unverified") == "voice_verified"
    assert tiers.action_tier("list_cards", "strong_verified") == "strong_verified"
    assert tiers.action_tier("get_balance", "voice_verified") == "strong_verified"
    assert tiers.action_tier("not_in_the_table", "unverified") == "strong_verified"


def test_read_only_is_the_call_actions_of_the_impls_that_change_nothing():
    assert catalogue.READ_ONLY == frozenset().union(*(i.call_actions for i in catalogue.IMPLS if not i.state_changing))
    assert catalogue.READ_ONLY == {"list_cards", "get_balance", "list_transactions"}
    assert catalogue.state_changing("freeze_card") and not catalogue.state_changing("get_balance")


def test_the_bank_rule_set_is_every_lookup_and_bank_action_call_action():
    want = {"bank." + a for i in catalogue.IMPLS if i.kind in ("lookup", "bank_action") for a in i.call_actions}
    assert BANK == want and "bank.freeze_card" in BANK and "bank.get_balance" in BANK
