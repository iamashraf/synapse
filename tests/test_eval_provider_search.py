"""The eval's search: the provider layer's answer in the shape /search returns, trimmed as the service trims."""
import pytest
from ground_fakes import FakeProvider, Reply, body, ev, grounding
from knowledge_fakes import count_words

from synapse.evals.answers import provider_search
from synapse.knowledge.ground.mapping import Unavailable
from synapse.knowledge.ground.router import from_file


@pytest.fixture
def fake():
    f = FakeProvider()
    yield f
    f.close()


def searcher(tmp_path, fake, cap=300):
    return provider_search(from_file(grounding(tmp_path, fake)), count_words, cap)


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


def test_an_outage_is_raised_never_a_refusal(tmp_path, fake):
    fake.reply = Reply(500)
    with pytest.raises(Unavailable):
        searcher(tmp_path, fake)("swift fee")
