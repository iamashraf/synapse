"""The first release of a spoken reply is a clause; the checks still judge it before it is spoken."""
from types import SimpleNamespace

import re

import pytest
from livekit.agents import FlushSentinel

from synapse.guard.profile import MaxSentencesCheck, TopicCheck
from synapse.knowledge.check import KnowledgeCheck
from synapse.workers.base import SynapseAgent
from synapse.workers.output import CLAUSE_LOOKAHEAD, CodeSaysOffer, FirstClause, MaskCheck, NoProductClaims, SentenceBuffer, checked_text
from tests.test_output_check import agen, collect, tool_chunk

HEAD = "Thanks for waiting on that,"
REST = " your replacement card is already on its way"  # CLAUSE_LOOKAHEAD characters or more: the head is released alone


def run(parts, *checks, first=None):
    first = first or FirstClause(lambda: True)
    out = collect(checked_text(agen(parts), [*checks, first]))
    return ["|" if isinstance(x, FlushSentinel) else x for x in out if isinstance(x, (str, FlushSentinel))]


def test_first_clause_is_released_before_the_sentence_ends_then_flushed_to_the_voice():
    assert run([HEAD + REST, " to you. It will arrive, I expect, on Friday. "]) == [
        HEAD, "|", REST + " to you. ", "It will arrive, I expect, on Friday. "]


def test_a_clause_waits_for_the_lookahead_so_a_short_sentence_is_released_whole():
    assert len(REST) >= CLAUSE_LOOKAHEAD
    assert run([HEAD + " your card is", " on its way. It will arrive on Friday. "]) == [
        HEAD + " your card is on its way. ", "It will arrive on Friday. "]
    buf = SentenceBuffer(clause=True)
    assert buf.feed(HEAD + REST[:CLAUSE_LOOKAHEAD - 1]) == [] and buf.feed(REST[CLAUSE_LOOKAHEAD - 1:]) == [HEAD]


@pytest.mark.parametrize("text", [
    "That's a general question about us, so I'll pass you to our general help team.",  # the live front door, n10c and n10d
    "This is a general question about our services, so I'll connect you to our general help team.",
    "I'll put you through to the right team, one moment while I get them for you now.",
])
def test_a_sentence_that_announces_a_transfer_gives_no_clause_and_is_dropped_whole_at_the_call(text):
    words = re.split(r"(?= )", text)  # streamed word by word, as the model does
    assert run([*words, tool_chunk("transfer")]) == []
    assert run([*words, tool_chunk("list_cards")]) == [text]  # no transfer: spoken, whole


def test_without_the_opt_in_only_sentences_are_released():
    out = collect(checked_text(agen([HEAD + " your card is", " on its way."]), [MaskCheck()]))
    assert out == [HEAD + " your card is on its way."]
    assert run([HEAD + " your card is", " on its way."], first=FirstClause(lambda: False)) == [HEAD + " your card is on its way."]


def test_only_the_first_release_of_a_reply_is_a_clause_across_tool_rounds():
    first = FirstClause(lambda: True)
    assert run(["Let me look that up.", tool_chunk("get_balance")], first=first) == ["Let me look that up."]
    assert run([HEAD + " your card is", " on its way."], first=first) == [HEAD + " your card is on its way."]


@pytest.mark.parametrize("text", [
    "The total for that order is 1, 250 pounds in all",
    "The total for that order is £1,250 in all today",
    "The rate on that account is 4.5, per cent each year",
    "The rate on that account is 45%, paid each year",
    "The amount on that account is £45, paid each year",
    "There are several ways to do this, e.g., online or by phone",
    "Your account number ends four zero, one one in our records",
    "The reference on your account is [withheld], as shown here",
    "The card we hold for you is ****, 4821 as shown here",
    "Your new PIN is ready for you, sent as agreed to 4821 today",
    "The passcode on the account, as we noted, is 482193 today",
])
def test_no_clause_cut_inside_a_number_abbreviation_or_mask(text):
    assert SentenceBuffer(clause=True).feed(text) == []


def test_the_clause_is_masked():
    out = run(["Your account 40118823 is all set up, and it is ready for you to use from today onwards", " as agreed."], MaskCheck())
    assert "|" in out and out[0].startswith("Your account ending eight eight two three is all set up,") and "4011" not in "".join(out)


def test_a_clause_is_not_counted_as_a_sentence():
    assert run([HEAD + REST, " to you. Anything else? "], MaxSentencesCheck(1)) == [
        HEAD, "|", REST + " to you. "]


def test_a_blocked_topic_late_in_the_sentence_refuses_all_of_it():
    check = TopicCheck({"investment_advice"}, "No advice.")
    assert run([HEAD + " and after a look at your account you should buy", " bitcoin now. More. "], check) == ["No advice."]
    check = TopicCheck({"investment_advice"}, "No advice.")
    assert run(["If you ask me about bitcoin, then my honest view today is that you should", " buy it. "], check) == ["No advice."]


@pytest.mark.parametrize("audio, enabled, spoken", [(object(), True, True), (object(), False, False), (None, True, False)])
def test_the_agent_cuts_a_clause_only_when_the_reply_is_heard(monkeypatch, audio, enabled, spoken):
    session = SimpleNamespace(output=SimpleNamespace(audio=audio, audio_enabled=enabled), userdata=None)
    monkeypatch.setattr(SynapseAgent, "session", property(lambda self: session))
    made = SynapseAgent.make_checks(SimpleNamespace(session=session, label="front_door", has_data_tool=lambda: False))
    assert next(c for c in made if isinstance(c, FirstClause)).open() is spoken


def test_an_offer_owed_by_code_drops_the_whole_sentence():
    assert run(["If that would help you at all, one of the people who know this account well, a", " colleague, can call. Done. "],
               CodeSaysOffer(lambda: True)) == ["Done. "]
    assert run(["Your card is blocked for now, and the new one we ordered for you last week", " is on its way. "], CodeSaysOffer(lambda: True)) == [
        "Your card is blocked for now, and the new one we ordered for you last week is on its way. "]


def test_the_knowledge_check_judges_the_whole_sentence():
    check = KnowledgeCheck({1: {"text": "The fee is £5 a month.", "source_id": "s"}}, refusal="Sorry.", partial="P.", disclosure="D.")
    out = run(["For that account you have, as the list of our charges says, the", " fee is £5 a month [1]. "], check)
    assert "".join(out).startswith("For that account you have, as the list of our charges says, the fee is £5 a month") and "|" not in out


def test_the_sentence_buffer_releases_a_first_clause_with_no_upper_limit():
    buf = SentenceBuffer(clause=True)
    assert buf.feed(HEAD + REST) == [HEAD]


def test_a_neutral_head_is_released_early_beside_the_product_claim_check_and_the_rest_is_judged():
    assert run([HEAD + REST, " to you. "], NoProductClaims()) == [HEAD, "|", REST + " to you. "]
    out = run([HEAD + REST, " in 30 days. "], NoProductClaims())
    spoken = "".join(x for x in out if x != "|")
    assert out[:2] == [HEAD, "|"] and "30 days" not in spoken and "documents" in spoken


def test_a_head_that_could_open_a_claim_is_held_with_its_sentence():
    parts = ["Your overdraft can be lowered, as long as the account has been open", " for more than 30 days. "]
    assert "|" not in run(parts, NoProductClaims()) and "30 days" not in "".join(run(parts, NoProductClaims()))
