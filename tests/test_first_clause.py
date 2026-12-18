"""The first release of a spoken reply is a clause; the checks still judge it before it is spoken."""
from types import SimpleNamespace

import pytest
from livekit.agents import FlushSentinel

from synapse.guard.profile import MaxSentencesCheck, TopicCheck
from synapse.knowledge.check import KnowledgeCheck
from synapse.workers.base import SynapseAgent
from synapse.workers.output import CodeSaysOffer, FirstClause, MaskCheck, SentenceBuffer, checked_text
from tests.test_output_check import agen, collect, tool_chunk

HEAD = "Thanks for waiting on that,"


def run(parts, *checks, first=None):
    first = first or FirstClause(lambda: True)
    out = collect(checked_text(agen(parts), [*checks, first]))
    return ["|" if isinstance(x, FlushSentinel) else x for x in out if isinstance(x, (str, FlushSentinel))]


def test_first_clause_is_released_before_the_sentence_ends_then_flushed_to_the_voice():
    assert run([HEAD + " your card is", " on its way. It will arrive, I expect, on Friday. "]) == [
        HEAD, "|", " your card is on its way. ", "It will arrive, I expect, on Friday. "]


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
    out = run(["Your account 40118823 is all set up, and", " ready to use."], MaskCheck())
    assert out[0].startswith("Your account ending eight eight two three is all set up,") and "4011" not in "".join(out)


def test_a_clause_is_not_counted_as_a_sentence():
    assert run([HEAD + " your card is", " on its way. Anything else? "], MaxSentencesCheck(1)) == [
        HEAD, "|", " your card is on its way. "]


def test_a_blocked_topic_late_in_the_sentence_refuses_all_of_it():
    check = TopicCheck({"investment_advice"}, "No advice.")
    assert run([HEAD + " you should buy", " bitcoin now. More. "], check) == ["No advice."]
    check = TopicCheck({"investment_advice"}, "No advice.")
    assert run(["If you ask me about bitcoin, then", " buy it. "], check) == ["No advice."]


@pytest.mark.parametrize("audio, enabled, spoken", [(object(), True, True), (object(), False, False), (None, True, False)])
def test_the_agent_cuts_a_clause_only_when_the_reply_is_heard(monkeypatch, audio, enabled, spoken):
    session = SimpleNamespace(output=SimpleNamespace(audio=audio, audio_enabled=enabled), userdata=None)
    monkeypatch.setattr(SynapseAgent, "session", property(lambda self: session))
    made = SynapseAgent.make_checks(SimpleNamespace(session=session))
    assert next(c for c in made if isinstance(c, FirstClause)).open() is spoken


def test_an_offer_owed_by_code_drops_the_whole_sentence():
    assert run(["If that would help you at all, a", " colleague can call. Done. "], CodeSaysOffer(lambda: True)) == ["Done. "]
    assert run(["Your card is blocked for now, and", " that is done. "], CodeSaysOffer(lambda: True)) == [
        "Your card is blocked for now, and that is done. "]


def test_the_knowledge_check_judges_the_whole_sentence():
    check = KnowledgeCheck({1: {"text": "The fee is £5 a month.", "source_id": "s"}}, refusal="Sorry.", partial="P.", disclosure="D.")
    out = run(["For that account you have, the", " fee is £5 a month [1]. "], check)
    assert "".join(out).startswith("For that account you have, the fee is £5 a month") and "|" not in out
