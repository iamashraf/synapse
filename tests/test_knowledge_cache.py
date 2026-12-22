"""The semantic answer cache holds public knowledge only, and the per-agent retrieval settings and backend seam work."""
import dataclasses

import pytest
from fastapi.testclient import TestClient
from knowledge_fakes import FakeEmbedder, count_words, drop_floor_for_fake_scores, write
from test_answerlog import rec

from synapse.guard import mask_display
from synapse.knowledge import result as gate
from synapse.knowledge.answerlog import AnswerLog
from synapse.knowledge.app import create_app
from synapse.knowledge.backend import KnowledgeBackend, load_backend
from synapse.knowledge.cache import AnswerCache
from synapse.knowledge.index import Index
from synapse.knowledge.passages import load_corpus
from synapse.knowledge.settings import RetrievalSettings

KEY = "a" * 32
Q = "what does a lost card replacement cost"
SPOKEN = "A replacement card costs five pounds."


class Calls:
    state = "unverified"

    def get_state(self, call_id, token, caller_sid=""):
        return {"state": self.state}


@pytest.fixture
def env(tmp_path, monkeypatch):
    drop_floor_for_fake_scores(monkeypatch)
    monkeypatch.setattr(gate, "GATE_THRESHOLD", 0.0)
    monkeypatch.setattr(gate, "LOW_CONFIDENCE_MARGIN", 0.0)
    write(tmp_path, "fees", "public", "# Fees\n\n## Cards\n\nA lost card replacement costs five pounds.")
    write(tmp_path, "members", "verified", "# Fees\n\n## Cards\n\nA lost card replacement is free for members.")
    index = Index.build(load_corpus(tmp_path, count_words), FakeEmbedder())
    calls = Calls()
    app = create_app(index=index, callstate=calls, answer_log=AnswerLog(tmp_path / "a.db"), settings={}, read_token="r" * 48,
                     write_token="w" * 48)
    return TestClient(app), calls, index


def ask(client, query=Q, key=KEY, agent="cards", call="c1"):
    body = {"call_id": call, "query": query, "tier": "verified"} | ({"cache_key": key} if key else {})
    return client.post("/search", json=body, headers={"Authorization": "Bearer t", "X-Synapse-Agent": agent}).json()


def store(client, passage_id, n=1, **over):
    fields = dict(answer_id=f"{n:032x}", agent="cards", question=Q, spoken=SPOKEN, status="cited", failures=[], cited=[passage_id],
                  passages=[{"passage_id": passage_id, "n": 1}], searched_tags=[], cache="miss", cache_key=KEY) | over
    assert client.post("/answers", json=rec(**fields).model_dump(mode="json"), headers={"Authorization": "Bearer t"}).status_code == 200


def public_id(client):
    return ask(client, key=None)["passages"][0]["passage_id"]


def test_a_public_answer_is_served_to_the_next_unverified_caller(env):
    client, _, _ = env
    pid = public_id(client)
    assert "cached" not in ask(client)
    store(client, pid)
    assert ask(client, call="c2")["cached"] == {"spoken": SPOKEN, "cited": [pid], "source": f"{1:032x}"}
    assert "cached" not in ask(client, key="b" * 32)        # another agent version
    assert "cached" not in ask(client, agent="loans")       # another agent
    assert "cached" not in ask(client, key=None)


def test_a_verified_caller_neither_fills_nor_reads_the_cache(env):
    client, calls, _ = env
    pid = public_id(client)
    calls.state = "strong_verified"
    store(client, pid)
    calls.state = "unverified"
    assert "cached" not in ask(client)
    store(client, pid, n=2)
    calls.state = "voice_verified"
    assert "cached" not in ask(client)


@pytest.mark.parametrize("over", [
    dict(cache_key=None),                                                     # the worker saw caller data or a tool result
    dict(status="partial"), dict(failures=["figures"]), dict(low_confidence=True),
    dict(question=mask_display("my card 4111 1111 1111 1111 is lost what does it cost")),   # as the worker posts it
    dict(question=mask_display("customer C1001 lost a card what does it cost")),
    dict(question="priya@example.com lost a card what does it cost"),
    dict(question="I am Priya and I lost my card what does it cost"),
    dict(question="what does card 8812 cost to replace"),
    dict(spoken="Sorry Priya, a replacement card costs five pounds."),        # a name no passage holds
    dict(spoken="Sorry PRIYA, a replacement card costs five pounds."),
    dict(spoken="Will, a replacement card costs five pounds."),
    dict(spoken="Your balance is 4,210 pounds."),                             # a figure no passage holds
])
def test_customer_data_is_never_stored(env, over):
    client, _, _ = env
    pid = public_id(client)
    store(client, pid, **over)
    assert "cached" not in ask(client, query=over.get("question", Q))


def test_a_verified_callers_answer_posted_after_hang_up_is_not_stored(env):
    client, calls, _ = env
    pid = public_id(client)
    calls.state = "ended"
    store(client, pid)
    calls.state = "unverified"
    assert "cached" not in ask(client)


def test_a_non_public_passage_is_never_stored(env):
    client, _, index = env
    private = next(p.passage_id for p in index.passages if p.audience == "verified")
    store(client, private)
    assert "cached" not in ask(client)


def test_an_incorrect_review_evicts_and_a_changed_index_misses(env):
    client, _, index = env
    pid = public_id(client)
    store(client, pid)
    client.post(f"/answers/{1:032x}/review", json={"verdict": "incorrect", "reviewer": "sup.ana"}, headers={"Authorization": "Bearer " + "w" * 48})
    assert "cached" not in ask(client)
    assert index.version != index.without(next(p.doc_id for p in index.passages)).version


def test_an_incorrect_review_of_a_hit_record_evicts_the_cached_answer(env):
    client, _, _ = env
    pid = public_id(client)
    store(client, pid)
    store(client, pid, n=2, cache="hit", cache_key=None, cache_source=f"{1:032x}")   # the worker's record of the call that heard the cached answer
    client.post(f"/answers/{2:032x}/review", json={"verdict": "incorrect", "reviewer": "sup.ana"}, headers={"Authorization": "Bearer " + "w" * 48})
    assert "cached" not in ask(client)


def test_only_a_near_identical_question_hits():
    cache, e = AnswerCache(), FakeEmbedder()
    cache.put(("k",), e.embed([Q])[0], "Five pounds.", ["x#1"], "a1", Q)
    assert cache.get(("k",), e.embed([Q])[0], 0.95, Q)
    other = "when is the branch open on sunday"
    assert cache.get(("k",), e.embed([other])[0], 0.95, other) is None


@pytest.mark.parametrize("stored, asked", [
    ("what is the fee for a lost card", "what is the fee for a lost card not a stolen one"),   # a negation the vectors barely move on
    ("can i add a second account holder", "can i not add a second account holder"),
    ("what is the limit, not the basic one", "what is not the limit, not the basic one"),
    ("how long is the overdraft review notice", "how long is the overdraft review notice in 30 days"),
    ("what does the overdraft cost per year", "what does the overdraft cost per two years"),
    ("what does the card cost in London", "what does the card cost"),
])
def test_a_lexical_difference_the_vectors_miss_is_a_miss(stored, asked):
    cache, v = AnswerCache(), FakeEmbedder().embed([Q])[0]   # one vector for both: similarity is 1, only the guard can refuse
    cache.put(("k",), v, "Five pounds.", ["x#1"], "a1", stored)
    assert cache.get(("k",), v, 0.95, stored)
    assert cache.get(("k",), v, 0.95, asked) is None


def test_a_cached_answer_expires_after_its_ttl():
    now, cache, v = [0.0], None, FakeEmbedder().embed([Q])[0]
    cache = AnswerCache(ttl_s=60, clock=lambda: now[0])
    cache.put(("k",), v, "Five pounds.", ["x#1"], "a1", Q)
    now[0] = 59
    assert cache.get(("k",), v, 0.95, Q)
    now[0] = 61
    assert cache.get(("k",), v, 0.95, Q) is None and not cache._rows


def test_agent_settings_pick_method_gate_and_cache(env):
    _, _, index = env
    assert index.search(Q, "unverified", method="keyword").passages
    assert index.search(Q, "unverified", min_score=1.0).status == "not_in_context"
    cfg = RetrievalSettings()
    assert (cfg.method, cfg.min_score, cfg.answer_cache, cfg.cache_similarity) == ("fused", None, True, 0.95)


def test_the_backend_is_pluggable(env, monkeypatch):
    _, _, index = env
    assert isinstance(index, KnowledgeBackend)
    monkeypatch.setattr("test_knowledge_cache.factory", lambda: (index, count_words, None), raising=False)
    assert load_backend("test_knowledge_cache:factory")[0] is index
    with pytest.raises(ValueError):
        load_backend("nonsense")


def test_a_follow_up_question_or_a_word_in_capitals_the_passage_holds_is_stored():
    from types import SimpleNamespace
    from synapse.knowledge.cache import storable
    p = [SimpleNamespace(heading_path="Fees > SWIFT", text="An urgent SWIFT payment costs £30 in US dollars or euros.")]
    q = "How much does a SWIFT payment cost?"
    for spoken in ("An urgent SWIFT payment costs £30. Are you asking about sending or receiving money?",
                   "An urgent SWIFT payment costs £30. Do you want to know about receiving one too?",
                   "An urgent SWIFT payment costs £30, in US dollars or euros."):
        assert storable(q, spoken, p), spoken
    assert not storable(q, "An urgent SWIFT payment costs £30 in UK pounds.", p)
