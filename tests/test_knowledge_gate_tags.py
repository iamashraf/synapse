"""Hard-floor gate and domain tags, end to end through the knowledge service on a small fixture corpus (FakeEmbedder, no model)."""
import logging

import pytest
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from knowledge_fakes import FakeEmbedder, count_words
from synapse.knowledge import search
from synapse.knowledge.app import create_app
from synapse.knowledge.index import Index
from synapse.knowledge.passages import load_corpus
from test_knowledge_app import FakeCallState, auth

FLOOR = 0.5   # stands in for the production floor under FakeEmbedder scores
FEES = "A SWIFT payment abroad costs 15 pounds and arrives in two days."
SAVE = "Our savings rate for new customers is 3 percent a year."
NEAR = "payment abroad savings rate new"   # shares words with both documents


def doc(root, name, tags, body):
    t = f"tags: {tags}\n" if tags else ""
    (root / f"{name}.md").write_text(f"---\naudience: public\napproved_by: compliance\neffective_date: 2026-01-01\n{t}---\n{body}", encoding="utf-8")


@pytest.fixture
def corpus(tmp_path):
    doc(tmp_path, "fees-x", "fees, international", f"# Fees\n## Abroad\n{FEES}")
    doc(tmp_path, "savings-x", "savings", f"# Savings\n## Rates\n{SAVE}")
    return tmp_path


@pytest.fixture
def client(corpus, monkeypatch):
    monkeypatch.setattr(search, "GATE_FLOOR", FLOOR)
    monkeypatch.setattr(search, "GATE_THRESHOLD", FLOOR)
    return TestClient(create_app(index=Index.build(load_corpus(corpus, count_words), FakeEmbedder()), callstate=FakeCallState()))


def post(client, query, **kw):
    return client.post("/search", json={"call_id": "u", "query": query, "tier": "unverified", **kw}, headers=auth("u")).json()


def test_floor_holds_when_configured_below(client, monkeypatch):
    weak = "savings rate payment"   # scores under the floor
    assert 0 < post(client, weak)["gate_score"] < FLOOR
    monkeypatch.setattr(search, "GATE_THRESHOLD", 0.0)   # an operator tries to lower the gate
    body = post(client, weak)
    assert body["status"] == "not_in_context" and body["passages"] == []


def test_configure_below_floor_fails_loudly_and_above_is_honoured(monkeypatch):
    monkeypatch.setattr(search, "GATE_FLOOR", FLOOR)
    monkeypatch.setattr(search, "GATE_THRESHOLD", FLOOR)
    with pytest.raises(ValueError):
        search.configure_threshold(FLOOR - 0.01)
    search.configure_threshold(0.9)
    assert search.effective_threshold() == 0.9


def test_unknown_tag_in_front_matter_fails_the_load(corpus):
    doc(corpus, "bad-x", "fees, mortgage-ish", "# Bad\n## H\nText here.")
    with pytest.raises(ValueError, match="unknown tag"):
        load_corpus(corpus, count_words)


def test_tags_are_loaded(corpus):
    tags = {p.doc_id: p.tags for p in load_corpus(corpus, count_words)}
    assert tags == {"fees-x": ("fees", "international"), "savings-x": ("savings",)}


def test_tag_filters_retrieval(client):
    assert {p["passage_id"].split("#")[0] for p in post(client, NEAR)["passages"]} == {"fees-x", "savings-x"}
    only = post(client, NEAR, tag="savings")
    assert [p["passage_id"].split("#")[0] for p in only["passages"]] == ["savings-x"]
    assert only["passages"][0]["tags"] == ["savings"]


def test_tag_gate_is_inside_the_tagged_domain(client):
    # the savings tag cannot be answered from the fees passage even though fees is the best match overall
    body = post(client, "SWIFT payment abroad costs 15 pounds", tag="savings")
    assert body["status"] == "not_in_context" and body["passages"] == []


def test_unknown_request_tag_is_rejected(client):
    r = client.post("/search", json={"call_id": "u", "query": NEAR, "tier": "unverified", "tag": "bogus"}, headers=auth("u"))
    assert r.status_code == 422


@pytest.fixture
def multi(corpus, client):
    doc(corpus, "cards-x", "cards", "# Cards\n## Lost\nA lost card is replaced within three days for free.")
    return TestClient(create_app(index=Index.build(load_corpus(corpus, count_words), FakeEmbedder()), callstate=FakeCallState()))


def docs(body):
    return {p["passage_id"].split("#")[0] for p in body["passages"]}


def test_tag_set_is_or_within_the_set_and_excludes_other_tags(multi):
    both = post(multi, "savings rate new lost card replaced", tags=["cards", "savings"])
    assert docs(both) == {"cards-x", "savings-x"}   # a card doc and a savings doc are both found
    assert "fees-x" not in docs(post(multi, NEAR, tags=["cards", "savings"]))   # a fees doc is not
    only = post(multi, "SWIFT payment abroad costs 15 pounds", tags=["cards", "savings"])
    assert only["status"] == "not_in_context"   # the gate looks only inside the set


def test_unknown_tag_in_set_is_rejected(multi):
    r = multi.post("/search", json={"call_id": "u", "query": NEAR, "tier": "unverified", "tags": ["savings", "bogus"]}, headers=auth("u"))
    assert r.status_code == 422


def test_search_refuses_an_unknown_tag_in_a_set(corpus):
    index = Index.build(load_corpus(corpus, count_words), FakeEmbedder())
    with pytest.raises(ValueError, match="unknown tag"):
        search.search(index, NEAR, "unverified", ("savings", "bogus"))


def test_audit_log_and_span_carry_doc_tag_and_score_not_text(client, caplog):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    with caplog.at_level(logging.INFO, logger="synapse.knowledge"), provider.get_tracer("t").start_as_current_span("req"):
        body = post(client, "SWIFT payment abroad costs 15 pounds", tag="fees")
    line = next(r.getMessage() for r in caplog.records if "gate_score" in r.getMessage())
    assert "tag=fees" in line and "fees-x#0" in line and f"{body['gate_score']:.4f}" in line
    assert "SWIFT" not in line and "pounds" not in line
    attrs = exporter.get_finished_spans()[0].attributes
    assert attrs["synapse.knowledge.tag"] == "fees" and attrs["synapse.knowledge.passages"] == "fees-x#0"
    assert attrs["synapse.knowledge.gate_score"] == pytest.approx(body["gate_score"])


# The owner's hard floor (2026-11-14): the tuning-split cosine threshold as shipped. Do not edit this literal to match a code change;
# lowering the floor is an owner decision.
OWNER_FLOOR = 0.6559138298034668


def test_floor_is_pinned_and_shipped_config_refuses_below_it():
    assert search.GATE_FLOOR == OWNER_FLOOR
    assert search.effective_threshold() >= OWNER_FLOOR
    for low in (0.1, 0.0, -1.0, float("nan"), OWNER_FLOOR - 1e-9):
        with pytest.raises(ValueError):
            search.configure_threshold(low)
    assert search.effective_threshold() >= OWNER_FLOOR


def test_threshold_at_or_above_floor_works(monkeypatch):
    monkeypatch.setattr(search, "GATE_THRESHOLD", search.GATE_FLOOR)
    search.configure_threshold(OWNER_FLOOR)
    assert search.effective_threshold() == OWNER_FLOOR
    search.configure_threshold(0.9)
    assert search.effective_threshold() == 0.9


def test_env_below_floor_stops_startup(monkeypatch):
    from synapse.knowledge import __main__ as entry
    monkeypatch.setenv("KNOWLEDGE_GATE_THRESHOLD", "0.1")
    monkeypatch.setattr(entry, "serve", lambda *a, **k: pytest.fail("served with a gate below the floor"))
    monkeypatch.setattr(entry, "serve_tls", lambda *a, **k: pytest.fail("served with a gate below the floor"))
    with pytest.raises(ValueError, match="hard floor"):
        entry.main()


def test_floor_is_not_read_from_env():
    import os, subprocess, sys
    env = {**os.environ, **{k: "0.1" for k in ("KNOWLEDGE_GATE_FLOOR", "GATE_FLOOR", "KNOWLEDGE_FLOOR", "KNOWLEDGE_GATE_THRESHOLD")}}
    out = subprocess.run([sys.executable, "-c", "from synapse.knowledge import search; print(search.GATE_FLOOR, search.effective_threshold())"],
                         env=env, capture_output=True, text=True, check=True).stdout.split()
    assert [float(x) for x in out] == [OWNER_FLOOR, OWNER_FLOOR]


def test_request_cannot_change_the_floor(client):
    weak = "savings rate payment"
    for field in ("floor", "threshold", "gate_floor"):
        body = post(client, weak, **{field: 0.0})
        assert "detail" in body or (body["status"] == "not_in_context" and body["passages"] == [])   # refused or ignored, never honoured
    assert post(client, weak)["status"] == "not_in_context"
