"""A bank tool that cannot reach call-state says the fixed line and, where the agent can hand the call over, offers a person
(the same rule as a connector tool that is unavailable): an error goes to a human, it never ends the call."""
import pytest
from fake_llm import call
from session_harness import Down, lost_card_harness

from synapse.workers import lines
from synapse.workers.lost_card import LostCard


@pytest.mark.parametrize("tool,args", [("list_cards", {}), ("check_balance", {}), ("list_transactions", {}),
                                       ("request_freeze", {"card": "card-1"}), ("order_replacement_card", {"card": "card-1"})])
def test_bank_down_offers_a_person_where_the_agent_can_hand_over(tmp_path, tool, args):
    h = lost_card_harness(tmp_path, responses=[call("go", tool, **args)], client=Down(),
                          start=lambda **k: LostCard(**{**k, "humans": True}))
    h.run("go")
    assert "request_human" in h.llm.tools[-1]
    assert [s.text for s in h.says][-1] == f"{lines.BANK_DOWN} {lines.HUMAN_OFFER}"
