"""Search with a refusal gate. The constants are chosen on the tuning split by scripts/eval_retrieval.py."""
from typing import Literal

from synapse.knowledge.index import Index, match_expression
from synapse.knowledge.passages import DOMAIN_TAGS, SHARED, Passage
from synapse.knowledge.result import SearchResult, effective_threshold

# recommended by `scripts/eval_retrieval.py --split tuning` (tuning split only)
METHOD: Literal["keyword", "vector", "fused"] = "fused"
QUERY_INSTRUCTION_ON: bool = True
GATE_SIGNAL: Literal["bm25_top", "cosine_top"] = "cosine_top"
TOP_K = 3


def gate_score(index: Index, query: str, tier: str, signal: str, qvec=None, scope: str = SHARED) -> float:
    if signal == "bm25_top":
        hits = index.keyword(query, tier, n=1, scope=scope)
    elif signal == "cosine_top":
        hits = index.vector(query, tier, n=1, instruct=QUERY_INSTRUCTION_ON, qvec=qvec, scope=scope)
    else:
        raise ValueError(f"unknown gate signal: {signal!r}")
    return float(hits[0][1]) if hits else 0.0


def rank(index: Index, query: str, tier: str, n: int, qvec=None, scope: str = SHARED,
         method: str | None = None) -> list[tuple[Passage, float]]:
    method = method or METHOD
    if method == "keyword":
        return index.keyword(query, tier, n, scope)
    if method == "vector":
        return index.vector(query, tier, n, instruct=QUERY_INSTRUCTION_ON, qvec=qvec, scope=scope)
    return index.fused(query, tier, n, instruct=QUERY_INSTRUCTION_ON, qvec=qvec, scope=scope)


def search(index: Index, query: str, tier: str, tag: str | tuple[str, ...] | None = None, scope: str = SHARED, top_k: int = TOP_K,
           method: str | None = None, min_score: float | None = None) -> SearchResult:
    tags = (tag,) if isinstance(tag, str) else tag   # a set of tags: a passage matches when it has any one (OR)
    if not match_expression(query):   # no searchable word (punctuation, emoji, stopwords only): nothing to ground on
        return SearchResult("not_in_context", 0.0, [])
    qvec = index.embed_query(query, QUERY_INSTRUCTION_ON) if needs_embedder() else None   # once for the gate and the ranking
    if tags is None:
        score = gate_score(index, query, tier, GATE_SIGNAL, qvec, scope)
    else:   # the gate looks only inside the tagged domain, so an off-domain best match cannot let a tagged answer through
        if bad := [t for t in tags if t not in DOMAIN_TAGS]:
            raise ValueError(f"unknown tag: {bad!r}")
        n = len(index)
        hits = index.vector(query, tier, n, instruct=QUERY_INSTRUCTION_ON, qvec=qvec, scope=scope) if GATE_SIGNAL == "cosine_top" else index.keyword(query, tier, n, scope=scope)
        tagged = [s for p, s in hits if set(tags) & set(p.tags)]
        score = max(tagged, default=0.0)
    if score < max(effective_threshold(), min_score or 0.0):   # an agent can only raise the gate
        return SearchResult("not_in_context", score, [])
    passages = [(p, s) for p, s in rank(index, query, tier, len(index) if tags else 50, qvec, scope, method) if tags is None or set(tags) & set(p.tags)][:top_k]
    return SearchResult("ok", score, passages) if passages else SearchResult("not_in_context", score, [])


def needs_embedder() -> bool:
    return METHOD != "keyword" or GATE_SIGNAL == "cosine_top"
