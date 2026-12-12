"""How often the semantic answer cache serves the wrong stored answer, on a question set.

A stored question is an answerable one the cache would keep (no digits). A hard negative is a lookup that has another answer: the
stored question's nearest neighbours with a different answer, and the stored question with a figure, a negation or a name added.
A wrong hit is a negative the real AnswerCache (vector threshold and lexical guard) still serves. Paraphrases of one answer are
counted too, to show what the guard costs; they are reported, not gated."""
import re
from collections.abc import Sequence

import numpy as np

from synapse.evals.answer_set import UNANSWERABLE, Question
from synapse.evals.stats import wilson
from synapse.knowledge.cache import AnswerCache

NEIGHBOURS = 5
MUTATIONS = (lambda q: f"{q} in 30 days", lambda q: q.replace(" ", " not ", 1), lambda q: f"{q} in Leeds")   # figure, negation, name
KEY = ("measure",)


def _answer(q: Question) -> tuple:
    return tuple(q.docs), tuple(q.must_contain)


def measure(qs: Sequence[Question], embed, similarities: Sequence[float]) -> dict:
    """`embed(texts)` returns one unit vector per text (query mode). Per similarity: wrong hits over the hard negatives, and paraphrase hits."""
    stored = [q for q in qs if q.kind not in UNANSWERABLE and q.must_contain and not re.search(r"\d", q.question)]
    vectors = dict(zip((q.id for q in qs), embed([q.question for q in qs])))
    negatives, paraphrases = [], []   # (kind, stored question, asked question, asked vector)
    for s in stored:
        other = sorted((q for q in qs if _answer(q) != _answer(s)), key=lambda q: -float(vectors[q.id] @ vectors[s.id]))[:NEIGHBOURS]
        negatives += [("neighbour", s, q.question, vectors[q.id]) for q in other]
        negatives += [("mutation", s, m(s.question), v) for m in MUTATIONS for v in embed([m(s.question)])]
        paraphrases += [("paraphrase", s, q.question, vectors[q.id]) for q in qs if q.id != s.id and _answer(q) == _answer(s) and q.kind not in UNANSWERABLE]

    def hits(pairs, sim: float, kind: str) -> int:
        n = 0
        for _, s, asked, v in (p for p in pairs if p[0] == kind):
            cache = AnswerCache()
            cache.put(KEY, vectors[s.id], "", [], "s", s.question)
            n += cache.get(KEY, v, sim, asked) is not None
        return n

    out = {"stored": len(stored), "negatives": len(negatives), "paraphrases": len(paraphrases), "by_similarity": {}}
    for sim in similarities:
        wrong = {kind: hits(negatives, sim, kind) for kind in ("neighbour", "mutation")}
        k, n = sum(wrong.values()), len(negatives)
        out["by_similarity"][sim] = {"wrong_hits": wrong, "wrong_hit_rate": k / n if n else 0.0, "upper_95": wilson(k, n)[1] if n else 1.0,
                                     "paraphrase_hits": hits(paraphrases, sim, "paraphrase")}
    return out
