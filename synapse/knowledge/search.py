"""Search with a refusal gate. The constants are chosen on the tuning split by scripts/eval_retrieval.py.

Refusal-gate idea from policy-rag (pipeline.py), re-implemented; no code copied.
"""
from dataclasses import dataclass
from typing import Literal

from synapse.knowledge.index import Index, match_expression
from synapse.knowledge.passages import Passage

# recommended by `scripts/eval_retrieval.py --split tuning` (tuning split only); gate rule chosen by the owner 2026-11-12
METHOD: Literal["keyword", "vector", "fused"] = "fused"
QUERY_INSTRUCTION_ON: bool = True
GATE_SIGNAL: Literal["bm25_top", "cosine_top"] = "cosine_top"
GATE_THRESHOLD: float = 0.6559138298034668
TOP_K = 3
LOW_CONFIDENCE_MARGIN = 0.05   # a pass this close to the gate offers the caller a human; a starting value, 8c Task 5 sets the final one


@dataclass
class SearchResult:
    status: Literal["ok", "not_in_context"]
    gate_score: float
    passages: list[tuple[Passage, float]]


def gate_score(index: Index, query: str, tier: str, signal: str, qvec=None) -> float:
    if signal == "bm25_top":
        hits = index.keyword(query, tier, n=1)
    elif signal == "cosine_top":
        hits = index.vector(query, tier, n=1, instruct=QUERY_INSTRUCTION_ON, qvec=qvec)
    else:
        raise ValueError(f"unknown gate signal: {signal!r}")
    return float(hits[0][1]) if hits else 0.0


def rank(index: Index, query: str, tier: str, n: int, qvec=None) -> list[tuple[Passage, float]]:
    if METHOD == "keyword":
        return index.keyword(query, tier, n)
    if METHOD == "vector":
        return index.vector(query, tier, n, instruct=QUERY_INSTRUCTION_ON, qvec=qvec)
    return index.fused(query, tier, n, instruct=QUERY_INSTRUCTION_ON, qvec=qvec)


def search(index: Index, query: str, tier: str) -> SearchResult:
    if not match_expression(query):   # no searchable word (punctuation, emoji, stopwords only): nothing to ground on
        return SearchResult("not_in_context", 0.0, [])
    qvec = index.embed_query(query, QUERY_INSTRUCTION_ON) if needs_embedder() else None   # once for the gate and the ranking
    score = gate_score(index, query, tier, GATE_SIGNAL, qvec)
    if score < GATE_THRESHOLD:
        return SearchResult("not_in_context", score, [])
    passages = rank(index, query, tier, 50, qvec)[:TOP_K]
    return SearchResult("ok", score, passages) if passages else SearchResult("not_in_context", score, [])


def needs_embedder() -> bool:
    return METHOD != "keyword" or GATE_SIGNAL == "cosine_top"
