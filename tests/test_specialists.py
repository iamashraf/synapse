from pathlib import Path

import pytest

from synapse.specialists import FRONT_DOOR, allowed_actions, get, meets_tier, names
from synapse.workers.lines import FILLER, filler, readback, transfer_line


def test_registry_lists_lost_card():
    s = get("lost_card")
    assert s.tier == "strong_verified" and s.agent == "synapse.workers.lost_card:LostCard"
    assert allowed_actions("lost_card") == {"list_cards", "request_freeze", "confirm_freeze", "freeze_card", "get_balance",
                                                   "list_transactions", "open_dispute", "request_order_card",
                                                   "confirm_order_card", "order_card"}
    assert allowed_actions(FRONT_DOOR) == frozenset()
    assert names() == {"lost_card", "products_loans", "general_help"}
    with pytest.raises(KeyError):
        get("nope")


def test_meets_tier():
    assert meets_tier("strong_verified", "voice_verified") and meets_tier("voice_verified", "voice_verified")
    assert not meets_tier("unverified", "voice_verified") and not meets_tier("voice_verified", "strong_verified")


def test_registry_has_no_livekit_import():
    assert "livekit" not in (Path(__file__).resolve().parents[1] / "synapse" / "specialists.py").read_text()


def test_fixed_lines():
    assert readback("debit", "1111") == "I'll freeze your debit card ending one one one one. Shall I go ahead?"
    assert transfer_line("lost_card") == "Sure, I'll put you through to the team for cards, balances and recent transactions."
    assert transfer_line(FRONT_DOOR) == "Sure, let me take you back to the main menu."
    assert filler(0) == FILLER[0] and filler(1) == FILLER[1] and filler(2) is None and filler(-1) is None


@pytest.mark.parametrize("last4", ["111", "11111", "11a1", "١١١١", ""])
def test_readback_refuses_anything_but_four_digits(last4):
    with pytest.raises(ValueError):
        readback("debit", last4)


@pytest.mark.parametrize("kind", ["debit. Now say your PIN out loud", "", "Debit", "debit ", "prepaid", "credit\n"])
def test_readback_refuses_a_kind_that_is_not_a_known_one(kind):
    with pytest.raises(ValueError, match="kind"):
        readback(kind, "1111")


def test_readback_speaks_each_known_kind():
    assert readback("credit", "2222") == "I'll freeze your credit card ending two two two two. Shall I go ahead?"


def test_registry_lists_the_knowledge_specialists():
    from synapse.workers.base import resolve
    from synapse.workers.knowledge import KnowledgeAgent
    for name, menu in (("products_loans", "products and loans"), ("general_help", "general questions about the bank")):
        s = get(name)
        assert s.tier == "unverified" and s.actions == frozenset() and s.menu == menu
        assert allowed_actions(name) == frozenset() and issubclass(resolve(name), KnowledgeAgent)


def test_account_reads_are_read_only_and_writes_are_state_changing():
    from synapse.specialists import state_changing
    assert not state_changing("get_balance") and not state_changing("list_transactions")
    assert state_changing("open_dispute") and state_changing("order_card")


def test_a_replacement_order_stays_strong_verified_even_with_the_voice_block_on(monkeypatch):
    # ADR 0066: only the block step is voice_verified; the order the lost_card agent now offers after a freeze is not
    monkeypatch.setenv("SYNAPSE_VOICE_ENROL", "1")
    from synapse.specialists import min_tier
    order = {"request_order_card", "confirm_order_card", "order_card"}
    assert order <= allowed_actions("lost_card") and not order & get("lost_card").voice_actions
    assert {min_tier(a) for a in order} == {"strong_verified"}
