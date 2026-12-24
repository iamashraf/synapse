"""A follow-up line sends the topic search first and the plain search only when that is below the floor or fails, one after the other."""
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
    """`first` (the plain query) and `follow` (the topic query) are each a reply body, a status code, or HANG."""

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
            if reply == HANG:
                await asyncio.sleep(30)
        except asyncio.CancelledError:
            self.cancelled.append(query)
            raise
        return httpx.Response(reply) if isinstance(reply, int) else httpx.Response(200, json=reply)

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
                while not fake.sent:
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


def test_the_topic_search_goes_first_and_an_answer_to_it_is_the_only_request(tmp_path):
    fake = Gated(HANG, SWIFT | {"gate_score": 0.5})
    g, result = _prefetch(tmp_path, fake)
    assert fake.sent == [BOTH] and fake.cancelled == []
    assert result.shown and g._gate == 0.5 and not g._low


def test_a_failed_topic_search_falls_to_the_plain_one(tmp_path):
    fake = Gated(SWIFT, 503)
    _, result = _prefetch(tmp_path, fake)
    assert result.shown and fake.sent == [BOTH, Q]


def test_a_none_from_the_topic_search_survives_a_failed_plain_search(tmp_path):
    fake = Gated(503, NOT_IN_CONTEXT)
    _, result = _prefetch(tmp_path, fake)
    assert result == knowledge_search.NOT_IN_CONTEXT and fake.sent == [BOTH, Q]


def test_both_searches_failing_still_raises(tmp_path):
    fake = Gated(503, 503)
    _, result = _prefetch(tmp_path, fake)
    assert result == knowledge_search.UNAVAILABLE


def test_the_searches_never_overlap(tmp_path):
    fake = Gated(_low(NOT_IN_CONTEXT, 0.2), _low(NOT_IN_CONTEXT, 0.2))
    inflight, peak = [0], [0]
    inner = fake.ahandle

    async def counted(request):
        inflight[0] += 1
        peak[0] = max(peak[0], inflight[0])
        try:
            return await inner(request)
        finally:
            inflight[0] -= 1
    fake.ahandle = counted
    _prefetch(tmp_path, fake)
    assert fake.sent == [BOTH, Q] and peak[0] == 1


def test_below_the_floor_the_follow_up_passages_are_used_and_both_replies_are_observed(tmp_path):
    fake = Gated(CARDS | {"gate_score": 0.6}, _low(NOT_IN_CONTEXT, 0.2))
    g, result = _prefetch(tmp_path, fake)
    assert fake.sent == [BOTH, Q] and [p["passage_id"] for p in result.shown] == [p["passage_id"] for p in CARDS["passages"]]
    assert g._gate == 0.6 and g._low


@pytest.mark.parametrize("follow", [HANG, NOT_IN_CONTEXT])
def test_one_budget_covers_both_searches(tmp_path, monkeypatch, follow):
    monkeypatch.setattr(knowledge_search, "PREFETCH_BUDGET", 0.6)
    monkeypatch.setattr(knowledge_search, "MIN_SEARCH_S", 0.5)   # under the budget: the second search is still sent
    fake = Gated(HANG, follow)
    _, result = _prefetch(tmp_path, fake)
    assert result == knowledge_search.UNAVAILABLE and fake.cancelled == [BOTH if follow == HANG else Q]


def test_a_topic_none_stands_when_too_little_budget_is_left_for_the_plain_search(tmp_path, monkeypatch):
    monkeypatch.setattr(knowledge_search, "PREFETCH_BUDGET", 0.3)
    monkeypatch.setattr(knowledge_search, "MIN_SEARCH_S", 0.5)   # the topic none leaves under this: no plain search, and the none is kept
    fake = Gated(SWIFT, NOT_IN_CONTEXT)
    _, result = _prefetch(tmp_path, fake)
    assert result == knowledge_search.NOT_IN_CONTEXT and fake.sent == [BOTH]


def test_with_nothing_held_too_little_budget_for_the_plain_search_is_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(knowledge_search, "PREFETCH_BUDGET", 0.3)
    monkeypatch.setattr(knowledge_search, "MIN_SEARCH_S", 0.5)
    fake = Gated(SWIFT, 503)
    _, result = _prefetch(tmp_path, fake)
    assert result == knowledge_search.UNAVAILABLE and fake.sent == [BOTH]


def test_the_plain_search_needs_a_provider_useful_time(tmp_path):
    assert knowledge_search.MIN_SEARCH_S == 1.5


def test_a_cancelled_turn_cancels_the_search_in_flight(tmp_path):
    fake = Gated(HANG, HANG)
    _, result = _prefetch(tmp_path, fake, cancel_after_send=True)
    assert result == "cancelled" and fake.cancelled == [BOTH] and fake.sent == [BOTH]


def test_no_topic_means_one_search(tmp_path):
    fake = Gated(SWIFT, HANG)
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
    words = "and what about for the cost?"   # names no product: it leans on the topic
    fake = Plain({f"{words} {TOPIC}": CARDS})
    assert _prefetch_words(tmp_path, fake, words).shown and fake.sent == [f"{words} {TOPIC}"]


def test_a_what_about_line_naming_a_new_product_sends_the_plain_search_only(tmp_path):
    words = "and what about for Everyday?"
    fake = Plain({words: CARDS, f"{words} {TOPIC}": SWIFT})
    assert _prefetch_words(tmp_path, fake, words).shown and fake.sent == [words]


def test_a_topic_passage_with_no_word_of_the_line_is_followed_by_the_plain_search_one_after_the_other(tmp_path):
    words = "and what about overdrafts?"
    fake = Plain({f"{words} {TOPIC}": SWIFT, words: CARDS})
    assert _prefetch_words(tmp_path, fake, words).shown and fake.sent == [f"{words} {TOPIC}", words] and fake.cancelled == []


def test_no_topic_means_one_search_for_a_follow_up_too(tmp_path):
    fake = Plain({})
    _prefetch_words(tmp_path, fake, "and what about for Everyday?", topic="")
    assert fake.sent == ["and what about for Everyday?"]
