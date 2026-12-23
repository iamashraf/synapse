"""The eval's search: the provider layer's answer in the shape /search returns, trimmed as the service trims."""
import asyncio
from pathlib import Path

import pytest
from knowledge_fakes import count_words

from synapse.evals import answers
from synapse.evals.answers import provider_search
from synapse.knowledge.ground.mapping import Unavailable
from synapse.knowledge.ground.router import from_file
from synapse.redteam.ground_fakes import FakeProvider, Reply, body, ev, grounding


@pytest.fixture
def fake():
    f = FakeProvider()
    yield f
    f.close()


def searcher(tmp_path, fake, cap=300):
    return provider_search(from_file(grounding(tmp_path, fake)), count_words, cap, asyncio.new_event_loop())


def test_a_found_answer_has_the_services_shape(tmp_path, fake):
    out = searcher(tmp_path, fake)("what does a SWIFT payment cost")
    (p,) = out["passages"]
    assert out["status"] == "ok" and out["low_confidence"] is False
    assert (p["n"], p["passage_id"], p["text"], p["tokens"]) == (1, "fake:fees@2026-01-01", "A SWIFT payment costs 15 pounds.", 6)
    assert fake.calls[0][1]["labels"] == ["public", "verified"]


def test_the_agents_tags_go_to_the_provider_and_the_cap_trims(tmp_path, fake):
    fake.reply = Reply(payload=body(evidence=[ev(text=("Fees apply. " * 40).strip())]))
    out = searcher(tmp_path, fake, cap=20)("fees", ("fees",))
    assert fake.calls[0][1]["tags"] == ["fees"] and out["passages"][0]["tokens"] <= 20


def test_none_is_not_in_context(tmp_path, fake):
    fake.reply = Reply(payload=body("none", reason="not_in_corpus"))
    out = searcher(tmp_path, fake)("mortgage rate")
    assert out["status"] == "not_in_context" and out["passages"] == []


def test_an_outage_is_retried_once_then_raised_never_a_refusal(tmp_path, fake, monkeypatch):
    monkeypatch.setattr(answers, "RETRY_PAUSE_S", 0.0)
    fake.reply = Reply(500)
    with pytest.raises(Unavailable):
        searcher(tmp_path, fake)("swift fee")
    assert len(fake.calls) == 2


class FailsOnce(Reply):
    """A 503 the first time it is sent, then the found answer."""
    sent = 0

    @property
    def status(self) -> int:
        self.sent += 1
        return 503 if self.sent == 1 else 200

    @status.setter
    def status(self, _value) -> None:
        pass


def test_one_failed_search_is_retried_and_the_retry_answers(tmp_path, fake, monkeypatch):
    monkeypatch.setattr(answers, "RETRY_PAUSE_S", 0.0)
    fake.reply = FailsOnce()
    assert searcher(tmp_path, fake)("what does a SWIFT payment cost")["status"] == "ok" and len(fake.calls) == 2


@pytest.fixture
def second():
    f = FakeProvider()
    yield f
    f.close()


def test_the_questions_agent_is_the_route_scope_and_the_label(tmp_path, fake, second):
    path = Path(grounding(tmp_path, fake, second))   # p0 is the default route's primary
    path.write_text(path.read_text().replace("[[route]]", '[[route]]\nname = "products"\nscope = ["products_loans"]\nprimary = "p1"\n\n[[route]]\nname = "default"', 1))
    search = provider_search(from_file(path), count_words, 300, asyncio.new_event_loop())
    search("what does a SWIFT payment cost", (), "general_help")
    assert fake.calls[0][1]["labels"] == ["public", "verified", "agent:general_help"] and second.calls == []
    search("what does a mortgage cost", (), "products_loans")
    assert second.calls[0][1]["labels"] == ["public", "verified", "agent:products_loans"]
    search("a question with no agent", ())
    assert fake.calls[-1][1]["labels"] == ["public", "verified"]


def test_every_question_runs_on_one_event_loop(tmp_path, fake):
    router = from_file(grounding(tmp_path, fake))
    loops, real = [], router.search

    async def spy(*a, **kw):
        loops.append(asyncio.get_running_loop())
        return await real(*a, **kw)
    router.search = spy
    search = provider_search(router, count_words, 300, asyncio.new_event_loop())
    search("what does a SWIFT payment cost")
    search("what does a SWIFT payment cost abroad")
    assert len(loops) == 2 and loops[0] is loops[1] and not loops[0].is_closed()
