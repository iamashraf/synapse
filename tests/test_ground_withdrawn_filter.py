"""Withdrawal is checked host-side (contract I3, review M5): evidence of a withdrawn document is dropped, fail closed and with an alert, whether
the provider answered just now or the answer comes from the cache. A write changes the index version, so the cache never outlives it."""
import asyncio
import logging

import pytest
from ingest_fakes import IngestFake
from ingest_harness import Harness

from synapse.knowledge.ground import router as gr
from synapse.knowledge.ground.mapping import Unavailable
from synapse.knowledge.settings import RetrievalSettings
from synapse.redteam.ground_fakes import ev

ASK = gr.Ask("what does a wire cost", "unverified", None, "shared", RetrievalSettings(), "")
CANARY = "CANARYTEXT8841"


@pytest.fixture
def two(tmp_path):
    a, b = IngestFake(), IngestFake()
    h = Harness(tmp_path, a, b)
    yield h, a, b
    h.close()
    a.close()
    b.close()


def search(h, ask=ASK):
    return asyncio.run(h.router.search(ask, 3.0))


def serve(fake, *docs):
    fake.ground_evidence = [ev(id=f"fake:{d}@2026-01-01", document_id=d, text=f"{CANARY} about {d}.") for d in docs]


def test_with_nothing_withdrawn_the_answer_passes_unchanged(two):
    h, a, _ = two
    serve(a, "fees")
    assert [p.doc_id for p, _ in search(h).result.passages] == ["fees"]


def test_evidence_of_a_withdrawn_document_is_dropped_and_the_rest_kept(two, caplog):
    h, a, _ = two
    serve(a, "fees", "cards")
    h.router.withdrawn = lambda: frozenset({"fees"})
    with caplog.at_level(logging.ERROR):
        served = search(h)
    assert [p.doc_id for p, _ in served.result.passages] == ["cards"]
    assert "withdrawn" in caplog.text and CANARY not in caplog.text


def test_when_every_item_is_a_withdrawn_document_that_provider_is_unavailable_and_the_next_one_answers(two):
    h, a, b = two
    serve(a, "fees")
    serve(b, "cards")
    h.router.withdrawn = lambda: frozenset({"fees"})
    served = search(h)
    assert served.by == "p1" and served.primary_error == "withdrawn_evidence"


def test_with_no_other_provider_a_withdrawn_answer_is_unavailable_never_a_none(tmp_path):
    a = IngestFake()
    h = Harness(tmp_path, a)
    serve(a, "fees")
    h.router.withdrawn = lambda: frozenset({"fees"})
    with pytest.raises(Unavailable, match="withdrawn_evidence"):
        search(h)
    h.close()
    a.close()


def test_a_cached_answer_is_screened_too_when_the_document_is_withdrawn_afterwards(two):
    h, a, b = two
    serve(a, "fees")
    serve(b, "cards")
    assert search(h).by == "p0"
    assert search(h).by == "cache"
    h.router.withdrawn = lambda: frozenset({"fees"})
    assert search(h).by == "p1"


def test_a_screened_answer_is_not_cached(two):
    h, a, _ = two
    serve(a, "fees", "cards")
    h.router.withdrawn = lambda: frozenset({"fees"})
    search(h)
    assert search(h).by == "p0"


def test_a_write_moves_the_read_cache_key_so_a_cached_answer_does_not_outlive_a_withdrawal(two):
    h, a, _ = two
    h.approve("wire-fees")
    serve(a, "wire-fees")
    h.engine.committed(["wire-fees"])
    assert search(h).by == "p0" and search(h).by == "cache"
    h.withdraw("wire-fees")
    h.engine.committed(["wire-fees"])
    a.ground_evidence = []
    assert search(h).by != "cache"
