"""The topic follow-up search runs beside the first one: used only when the first is below the floor, dropped otherwise."""
import asyncio
import json

import httpx
import pytest

from synapse.workers import knowledge_client, knowledge_search
from test_knowledge_agents import CARDS, NOT_IN_CONTEXT, SWIFT, FakeKnowledge, kharness

Q, TOPIC = "can i check how much it is for me", "How much is a SWIFT payment"
BOTH = f"{Q} {TOPIC}"
HANG = "hang"


class Gated(FakeKnowledge):
    """`first` and `follow` are each a reply body, a status code, or HANG. The first answers only once the follow-up is in."""

    def __init__(self, first, follow):
        super().__init__()
        self.plan = {Q: first, BOTH: follow}
        self.sent: list[str] = []
        self.cancelled: list[str] = []

    async def ahandle(self, request):
        query = json.loads(request.content)["query"]
        self.sent.append(query)
        reply = self.plan[query]
        try:
            if query == Q and reply != HANG:
                async with asyncio.timeout(1):
                    while BOTH in self.plan and BOTH not in self.sent and self.parallel:
                        await asyncio.sleep(0)
            if reply == HANG:
                await asyncio.sleep(30)
        except asyncio.CancelledError:
            self.cancelled.append(query)
            raise
        return httpx.Response(reply) if isinstance(reply, int) else httpx.Response(200, json=reply)

    parallel = True

    def client(self, call_id, agent):
        return knowledge_client.KnowledgeClient(call_id, "tok", agent=agent, base_url="http://k", transport=httpx.MockTransport(self.ahandle))


def _prefetch(tmp_path, fake, topic=TOPIC, cancel_after_send=False):
    h = kharness(tmp_path, knowledge=fake)
    g = h.session.current_agent.grounding
    g._topic = topic

    async def go():
        task = asyncio.create_task(g.prefetch(Q, filler=False))
        if cancel_after_send:
            async with asyncio.timeout(1):
                while len(fake.sent) < 2:
                    await asyncio.sleep(0)
            task.cancel()
        try:
            result = await task
        except asyncio.CancelledError:
            result = "cancelled"
        left = [t for t in asyncio.all_tasks() if "search" in repr(t.get_coro()) and not t.done()]
        return result, left

    result, left = h.runner.run(go())
    assert left == []
    return g, result


def _low(body, gate):
    return body | {"gate_score": gate, "low_confidence": True}


def test_the_follow_up_is_sent_beside_the_first_and_dropped_when_the_first_answers(tmp_path):
    fake = Gated(SWIFT | {"gate_score": 0.5}, HANG)
    g, result = _prefetch(tmp_path, fake)
    assert fake.sent == [Q, BOTH] and fake.cancelled == [BOTH]
    assert result.shown and g._gate == 0.5 and not g._low


def test_a_failed_follow_up_does_not_fail_an_answered_first_search(tmp_path):
    fake = Gated(SWIFT, 503)
    _, result = _prefetch(tmp_path, fake)
    assert result.shown


def test_below_the_floor_the_follow_up_passages_are_used_and_both_replies_are_observed(tmp_path):
    fake = Gated(_low(NOT_IN_CONTEXT, 0.2), CARDS | {"gate_score": 0.6})
    g, result = _prefetch(tmp_path, fake)
    assert [p["passage_id"] for p in result.shown] == [p["passage_id"] for p in CARDS["passages"]]
    assert g._gate == 0.6 and g._low


@pytest.mark.parametrize("first", [HANG, NOT_IN_CONTEXT])
def test_one_budget_covers_both_searches(tmp_path, monkeypatch, first):
    monkeypatch.setattr(knowledge_search, "PREFETCH_BUDGET", 0.2)
    fake = Gated(first, HANG)
    _, result = _prefetch(tmp_path, fake)
    assert result == knowledge_search.UNAVAILABLE and BOTH in fake.cancelled


def test_a_cancelled_turn_cancels_both_searches(tmp_path):
    fake = Gated(HANG, HANG)
    _, result = _prefetch(tmp_path, fake, cancel_after_send=True)
    assert result == "cancelled" and sorted(fake.cancelled) == sorted([Q, BOTH])


def test_no_topic_means_one_search(tmp_path):
    fake = Gated(SWIFT, HANG)
    fake.parallel = False
    _prefetch(tmp_path, fake, topic="")
    assert fake.sent == [Q]


class Plain(Gated):
    """Replies by query from `plan`, NOT_IN_CONTEXT for any other, no waiting for a follow-up."""
    parallel = False

    def __init__(self, plan):
        super().__init__(None, None)
        self.plan = plan

    async def ahandle(self, request):
        query = json.loads(request.content)["query"]
        self.plan.setdefault(query, NOT_IN_CONTEXT)
        return await super().ahandle(request)


def _prefetch_words(tmp_path, fake, words, topic=TOPIC):
    h = kharness(tmp_path, knowledge=fake)
    g = h.session.current_agent.grounding
    g._topic = topic
    return h.runner.run(g.prefetch(words, filler=False))


STANDALONE = "What does card use abroad cost"


def test_a_line_that_names_its_subject_sends_one_search_beside_a_last_topic(tmp_path):
    fake = Plain({STANDALONE: CARDS})
    assert _prefetch_words(tmp_path, fake, STANDALONE).shown and fake.sent == [STANDALONE]


def test_a_judged_none_on_a_line_that_names_its_subject_is_final(tmp_path):
    fake = Plain({})
    assert _prefetch_words(tmp_path, fake, STANDALONE) == knowledge_search.NOT_IN_CONTEXT and fake.sent == [STANDALONE]


def test_a_what_about_line_sends_the_topic_search_beside_it(tmp_path):
    words = "and what about for Everyday?"
    fake = Plain({f"{words} {TOPIC}": CARDS})
    assert _prefetch_words(tmp_path, fake, words).shown and fake.sent == [words, f"{words} {TOPIC}"]


def test_no_topic_means_one_search_for_a_follow_up_too(tmp_path):
    fake = Plain({})
    _prefetch_words(tmp_path, fake, "and what about for Everyday?", topic="")
    assert fake.sent == ["and what about for Everyday?"]
