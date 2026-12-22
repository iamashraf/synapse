"""Per-agent chunking and embedding: schema, the index each agent searches, and when it is built."""
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from knowledge_fakes import FakeEmbedder, count_words, drop_floor_for_fake_scores, write
from synapse.knowledge import search
from synapse.knowledge import result as gate
from synapse.knowledge.app import create_app
from synapse.knowledge.index import Index
from synapse.knowledge.passages import load_corpus
from synapse.knowledge.settings import DEFAULT_EMBEDDING, RetrievalSettings, available_embeddings
from test_knowledge_app import FakeCallState, auth

BODY = "# Policy\n## Complaints\n" + " ".join(f"Sentence number {i} about complaints is answered within eight weeks." for i in range(40))


def test_defaults_keep_todays_chunking():
    assert RetrievalSettings().index_profile == (320, 60, DEFAULT_EMBEDDING)   # load_corpus's own defaults


@pytest.mark.parametrize("bad", [{"chunk_tokens": 63}, {"chunk_tokens": 481}, {"chunk_overlap": -1}, {"chunk_tokens": 100, "chunk_overlap": 51},
                                 {"embedding": "../x"}, {"embedding": ""}])
def test_bad_chunking_refused(bad):
    with pytest.raises(ValidationError):
        RetrievalSettings(**bad)


def test_the_default_embedding_is_always_offered_and_a_half_installed_one_is_not(tmp_path, monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_MODEL_DIR", str(tmp_path / DEFAULT_EMBEDDING))
    for name, files in (("other", ("model.onnx", "tokenizer.json")), ("half", ("model.onnx",))):
        (tmp_path / name).mkdir()
        for f in files:
            (tmp_path / name / f).write_bytes(b"")
    assert available_embeddings() == [DEFAULT_EMBEDDING, "other"]


@pytest.fixture
def service(tmp_path, monkeypatch):
    drop_floor_for_fake_scores(monkeypatch)
    monkeypatch.setattr(gate, "GATE_THRESHOLD", 0.0)
    monkeypatch.setattr(search, "GATE_SIGNAL", "cosine_top")
    write(tmp_path, "policy", "public", BODY)
    built = []

    def for_profile(profile):
        built.append(profile)
        return Index.build(load_corpus(tmp_path, count_words, profile[0], profile[1]), FakeEmbedder())

    base = Index.build(load_corpus(tmp_path, count_words), FakeEmbedder())
    app = create_app(index=base, callstate=FakeCallState(), for_profile=for_profile,
                     settings={"small": RetrievalSettings(chunk_tokens=100, chunk_overlap=10, top_k=6)})
    return TestClient(app), base, built


def post(c, agent):
    return c.post("/search", json={"call_id": "u", "query": "complaints answered eight weeks", "tier": "unverified"},
                  headers={**auth("u"), "X-Synapse-Agent": agent}).json()


def test_an_agent_with_its_own_chunking_searches_its_own_index_built_once(service):
    c, base, built = service
    small, other = post(c, "small"), post(c, "other")
    post(c, "small")
    assert built == [(100, 10, DEFAULT_EMBEDDING)]   # one build for two searches; the default agent builds nothing
    assert max(len(p["text"].split()) for p in small["passages"]) <= 100 < len(base.passages[0].text.split())
    assert {p["passage_id"] for p in other["passages"]} == {p.passage_id for p in base.passages}
