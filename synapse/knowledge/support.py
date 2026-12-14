"""Which shown passages support a sentence the model wrote: code does the attribution the model's [n] markers used to do.

A passage supports a sentence when one of its lines is close to the sentence in meaning (local bge embedding, cosine) and
the sentence's content words are mostly in the passage. Both floors were measured by scripts/measure_support.py. No network
and no model call: a sentence costs one local embedding. If the embedder fails nothing is supported (fail closed).
"""
import logging
import re
from collections.abc import Mapping, Sequence
from functools import lru_cache

import numpy as np

from synapse.knowledge.embed import BgeEmbedder, Embedder, model_dir

log = logging.getLogger(__name__)

MIN_COSINE = 0.74    # the sentence against the closest line of the passage
MIN_OVERLAP = 0.50   # share of the sentence's content words found in the passage
_WORD = re.compile(r"[a-z0-9£%]+")
_STOP = frozenset("""a an and are as at be been but by can could do does for from get gets had has have how i if in into is it its
may me my no not of on or our so than that the their them then there these they this to up us was we were what when where which
who will with would you your also all any each every more most only other some such too very just""".split())
_MAX_UNITS = 4096


def _stem(w: str) -> str:
    for suffix in ("ing", "ed", "es", "s"):
        if w.endswith(suffix) and len(w) - len(suffix) >= 3:
            return w[:-len(suffix)]
    return w


def content_words(text: str) -> set[str]:
    return {_stem(w) for w in _WORD.findall(text.lower()) if w not in _STOP and len(w) > 1}


def _lines(passage: Mapping) -> list[str]:
    """The passage's own lines and sentences: a short claim is compared with the line that states it, not with a whole table."""
    out = [f"{passage.get('heading_path', '')}: {s}".strip(": ") for line in str(passage.get("text", "")).splitlines()
           for s in re.split(r"(?<=[.!?])\s+", line) if s.strip() and not set(s) <= set("|-: ")]
    return out or [str(passage.get("text", ""))]


class SupportMatcher:
    def __init__(self, embedder: Embedder | None = None, *, min_cosine: float = MIN_COSINE, min_overlap: float = MIN_OVERLAP) -> None:
        self._embedder = embedder
        self.min_cosine, self.min_overlap = min_cosine, min_overlap
        self._vectors: dict[str, np.ndarray] = {}

    def _embed(self) -> Embedder:
        if self._embedder is None:
            self._embedder = _default_embedder()
        return self._embedder

    def _unit_vectors(self, units: list[str]) -> np.ndarray:
        new = [u for u in dict.fromkeys(units) if u not in self._vectors]
        if new:
            if len(self._vectors) + len(new) > _MAX_UNITS:
                self._vectors.clear()
            self._vectors.update(zip(new, self._embed().embed(new)))
        return np.vstack([self._vectors[u] for u in units])

    def scores(self, sentence: str, passage: Mapping) -> tuple[float, float]:
        """(best line cosine, content-word overlap) of the sentence against one passage."""
        units = _lines(passage)
        cosine = float((self._unit_vectors(units) @ self._embed().embed([sentence])[0]).max())
        words = content_words(sentence)
        have = content_words(f"{passage.get('heading_path', '')} {passage.get('text', '')}")
        return cosine, len(words & have) / len(words) if words else 0.0

    def match(self, sentence: str, passages: Sequence[Mapping]) -> list[Mapping]:
        """The shown passages that support the sentence, in the order shown; [] when none does or the embedder fails."""
        try:
            hits = [p for p in passages if (s := self.scores(sentence, p))[0] >= self.min_cosine and s[1] >= self.min_overlap]
        except Exception as e:  # the type only: the message may hold caller text
            log.warning("support match failed: %s", type(e).__name__)
            return []
        return hits


@lru_cache(maxsize=1)
def _default_embedder() -> Embedder:
    return BgeEmbedder(model_dir())


@lru_cache(maxsize=1)
def default_matcher() -> SupportMatcher:
    return SupportMatcher()
