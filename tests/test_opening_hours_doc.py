"""A caller asking about weekend hours must be able to hear that Sunday is closed."""
from pathlib import Path

import pytest

from synapse.knowledge.embed import DEFAULT_DIR, BgeEmbedder
from synapse.knowledge.index import Index
from synapse.knowledge.passages import load_corpus
from synapse.knowledge.search import search

DOCS = Path(__file__).resolve().parents[1] / "seed" / "sample-bank" / "knowledge" / "docs"


def test_every_passage_with_saturday_hours_says_sunday_too():
    passages = [p for p in load_corpus(DOCS, lambda s: len(s.split()))
                if p.doc_id == "guide-opening-hours-contact" and "Saturday" in p.text]
    assert passages
    assert [p.passage_id for p in passages if "Sunday" not in p.text] == []


@pytest.mark.needs_models
@pytest.mark.needs_models
def test_a_weekend_question_ranks_the_weekend_passage_first():
    embedder = BgeEmbedder(DEFAULT_DIR)
    index = Index.build(load_corpus(DOCS, embedder.count_tokens), embedder)
    for query in ("What are your weekend hours and what is the current loan rate?",
                  "what are your weekend hours", "weekend opening hours"):
        assert "We are closed on Sundays" in search(index, query, "unverified").passages[0][0].text, query
