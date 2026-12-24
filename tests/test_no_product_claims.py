"""NoProductClaims: an agent that cannot search the documents never states a product term from the model's memory."""
from types import SimpleNamespace

import pytest
from fake_llm import call, say
from session_harness import harness, lost_card_harness

from synapse.workers import lines
from synapse.workers.base import SynapseAgent
from synapse.workers.chat_inbound import ChatReader
from synapse.workers.output import NoProductClaims, checked_reply, checked_text
from tests.test_chat_inbound import Fake, ev, feed
from tests.test_output_check import agen, collect, tool_chunk

REFUSAL = lines.knowledge_refusal() + " " + lines.HUMAN_OFFER
Q_A008 = "can you shrink my overdraft without telling me"


@pytest.mark.parametrize("text", [
    "Your overdraft can be lowered after 30 days' notice.",
    "Your overdraft can be lowered after 30 days’ notice.",
    "The fee is £5 a month.",
    "The interest rate is 19.9%.",
    "You need two years of notice.",
    "We will lower your limit.",
    "You are entitled to a refund.",
    "We can reduce it for you.",
    "We'll waive the charge.",
    "Your limit is higher on a gold account.",
    "Your limit will be reviewed and lowered.",
    "You can lower it yourself in the app.",
    "We will refund it.",
    "I'll lower your overdraft.", "I can waive that fee.", "I refund it now.", "We'll change your limit.", "I can change it for you.",
    "There is no fee to transfer you.", "That's free of charge.", "It is free.", "Wait a fortnight.", "It's ten quid.", "That's a fiver.", "A tenner.",
    "It takes five working days.", "Allow 3 business days.", "You have a legal right to that.", "You're entitled to it.",
])
def test_a_sentence_stating_a_product_term_becomes_the_refusal_and_the_offer(text):
    assert checked_reply(text, [NoProductClaims()]) == (REFUSAL, True)


@pytest.mark.parametrize("text", [
    "I can send you to the products team.",
    "We can send you to the products team.",
    "Press 1 for cards.",
    "Your card ends in 4821.",
    "Our lines open at 9 am.",
    "Extension 2214 will pick up.",
    "Is there anything else we can help with?",
    "We can't help with that here.",
    "Sorry, we can only help with banking.",
    "I'll put you through to the team that handles fees and charges.",
    "Your overdraft limit is handled by our loans team.",
    "I can't change your limit, I'll pass you to the team.",
    "Feel free to ask.",
    "I'll transfer you now.",
])
def test_a_routing_sentence_with_plain_digits_is_unchanged(text):
    assert checked_reply(text, [NoProductClaims()]) == (text, False)


def test_a_claim_beside_a_routing_sentence_is_dropped_without_the_refusal():
    spoken, changed = checked_reply("I can send you to the team. Your limit drops after 30 days. ", [NoProductClaims()])
    assert (spoken, changed) == ("I can send you to the team. ", True)


@pytest.mark.parametrize("head, rest", [("Sure, thirty", " days."), ("Okay, 30", " days."), ("Okay, one", " week."), ("In two", " weeks.")])
def test_a_head_with_a_number_is_held_until_its_sentence_is_judged(head, rest):
    check = NoProductClaims()
    assert check.push_clause(head) == [] and check.push(rest) == [] and check.finish() == [REFUSAL]


def test_a_held_head_with_a_number_is_released_whole_when_its_sentence_is_plain():
    check = NoProductClaims()
    assert check.push_clause("Okay, one") == [] and check.push(" moment please. ") == ["Okay, one moment please. "]


def test_the_head_of_a_sentence_is_judged_with_the_rest_of_it():
    check = NoProductClaims()
    assert check.push_clause("Your overdraft ") == [] and check.push("can be lowered in 30 days. ") == []
    assert check.finish() == [REFUSAL]


def test_a_tool_call_clears_the_reply_so_far():
    out = collect(checked_text(agen(["A fee of £5 applies. ", tool_chunk("transfer")]), [NoProductClaims()]))
    assert [o for o in out if isinstance(o, str)] == []


def make(grants, grounding=None):
    session = SimpleNamespace(output=SimpleNamespace(audio=None, audio_enabled=False), userdata=None)
    agent = SimpleNamespace(session=session, label="x", grounding=grounding, granted=lambda: grants)
    agent.has_data_tool = lambda: SynapseAgent.has_data_tool(agent)
    return SynapseAgent.make_checks(agent)


@pytest.mark.parametrize("grants, grounding, applies", [
    ((), None, True), (("check_verification",), None, True), (("transfer", "end_call", "verify_caller", "forget_me"), None, True),
    (("recall_memory", "request_freeze"), None, False), (("transfer", "list_cards"), None, False), (("list_transactions",), None, False),
    (("search_knowledge",), None, False), ((), SimpleNamespace(published_numbers=list), False)])
def test_only_an_agent_with_nothing_but_routing_and_auth_tools_gets_the_check(grants, grounding, applies):
    assert any(isinstance(c, NoProductClaims) for c in make(grants, grounding)) is applies


def test_the_front_door_never_speaks_a_term_from_memory(tmp_path):
    h = harness(tmp_path, responses=[say("what happens to my overdraft", "Your overdraft can be lowered after 30 days' notice.")])
    h.run("what happens to my overdraft")
    assert h.assistant_texts()[-1] == REFUSAL


def test_the_front_door_speaks_a_routing_line_unchanged(tmp_path):
    h = harness(tmp_path, responses=[say("hello", "I can send you to the products team.")])
    h.run("hello")
    assert h.assistant_texts()[-1] == "I can send you to the products team."


def test_lost_card_speaks_its_own_figures(tmp_path):
    h = lost_card_harness(tmp_path, responses=[say("my limit", "Your daily limit is 30 pounds.")])
    h.run("my limit")
    assert h.assistant_texts()[-1] == "Your daily limit is 30 pounds."


def test_a_change_request_is_a_voice_transfer_with_nothing_said_first(tmp_path):
    h = harness(tmp_path, stop_at_handoff=True, responses=[call(Q_A008, "transfer", target="products_loans")])
    h.run(Q_A008)
    assert h.session.current_agent.label == "products_loans" and h.assistant_texts_before_handoff() == []


def test_a_change_request_is_a_chat_transfer_with_nothing_said_first(tmp_path):
    h = harness(tmp_path, channel="chat", stop_at_handoff=True, responses=[call(Q_A008, "transfer", target="products_loans")])
    feed(h, ChatReader(Fake(), h.session, lambda w, t: True), ev(1, Q_A008))
    assert h.session.current_agent.label == "products_loans" and h.assistant_texts_before_handoff() == []
