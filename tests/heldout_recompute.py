"""Recompute the held-out metrics and compare them with knowledge/eval/results.json.

Not collected by the default run (the file name does not match test_*.py). Run it only by name, and only to check
that the recorded numbers still reproduce, never to tune:  .venv/bin/python -m pytest tests/heldout_recompute.py
Failure messages carry metric names and values only, never question ids or text.
"""
import json

import pytest

from scripts.eval_retrieval import evaluate, load_questions
from synapse.knowledge.embed import BgeEmbedder, model_dir
from synapse.knowledge.index import Index
from synapse.knowledge.passages import load_corpus
from test_knowledge_corpus import DOCS

RESULTS = json.loads((DOCS.parent / "eval" / "results.json").read_text(encoding="utf-8"))
METRICS = ("recall_at_3", "mrr", "false_refusal", "false_answer_out_of_scope", "false_answer_near_miss")


@pytest.fixture(scope="module")
def recomputed() -> dict:
    bge = BgeEmbedder(model_dir())
    index = Index.build(load_corpus(DOCS, bge.count_tokens), bge)
    report = evaluate(index, [q for q in load_questions() if q["split"] == "heldout"])
    return {m: report[m] for m in METRICS}   # only the numbers leave this fixture


@pytest.mark.parametrize("name", METRICS)
def test_heldout_reproduces_the_recorded_value(recomputed, name):
    # abs=0.02: the recorded numbers came from macOS; the service runs on Linux arm64
    recorded = RESULTS["heldout"][name]
    assert recomputed[name] == pytest.approx(recorded, abs=0.02), f"{name}: recomputed {recomputed[name]:.3f}, recorded {recorded:.3f}"
