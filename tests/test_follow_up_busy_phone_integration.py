"""The follow-up search, the public-number allow-list and the no-search claim check together: a busy 429 on the topic search falls to the plain one,
the cited bank phone reaches the caller, a caller's own number never does, and an agent without search never states a figure from memory."""
from fake_llm import say
from knowledge_fakes import psg
from session_harness import harness
from test_knowledge_agents import ok, kharness
from test_knowledge_follow_up import BOTH, Gated, Q
from synapse.workers import lines

BANK = "020 7946 0100"
CONTACT = ok(psg("contact#1", text=f"The main phone number for general enquiries is {BANK}.", document="Contact", audience="public"))


def test_a_busy_topic_search_falls_to_the_plain_one_and_only_the_bank_phone_is_spoken(tmp_path):
    fake = Gated(CONTACT, 429)   # the topic search is shed busy; the plain search answers
    h = kharness(tmp_path, knowledge=fake, responses=[say(Q, f"Our enquiries line is {BANK} [1]. Your card 4111 1111 1111 1234 is noted.")])
    h.session.current_agent.grounding._topic = "How much is a SWIFT payment"
    h.run(Q)
    assert fake.sent == [BOTH, Q]
    spoken = h.assistant_texts()[-1]
    assert BANK in spoken and "4111" not in spoken and "1234" not in spoken


def test_an_agent_without_search_replaces_a_figure_claim_with_the_refusal_and_offer(tmp_path):
    h = harness(tmp_path, responses=[say("what is the fee", "The fee is £5 a month.")])
    h.run("what is the fee")
    assert h.assistant_texts()[-1] == lines.knowledge_refusal() + " " + lines.HUMAN_OFFER
