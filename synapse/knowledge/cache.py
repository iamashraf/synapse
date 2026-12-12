"""Semantic answer cache for public knowledge. In memory, per process.

An answer gets in only from a turn the worker marked clean (no caller data, no tool result), on a call that is not verified,
with public passages only, and only when its words can be traced to those passages."""
import re
import threading
from collections.abc import Sequence

import numpy as np

from synapse.guard import mask_display
from synapse.knowledge.answers import figures_supported

MAX_ENTRIES = 256   # shortcut: in memory, oldest dropped first and a linear scan; a shared store when there is more than one replica
_SELF = re.compile(r"\b(i am|i'?m|my name|this is|it'?s me|speaking|called)\b|\d", re.I)
_PRIVATE = re.compile(r"[\[@]")
_STARTERS = frozenset("a an and as at but by call for from here if in it its no not of on once our please so that the their there these "
                      "they this to we when with yes you your i "
                      # a follow-up question's first word; never "will" or "may", which are names
                      "are is do does did can could would should what how which who where why have has".split())


def storable(question: str, spoken: str, passages: Sequence) -> bool:
    """A second line behind the worker's check: the caller's own words must not carry a name or number into the answer."""
    # the worker masks before it posts, so a placeholder ("[number withheld]", "[customer]") means the caller said something private
    if not passages or _PRIVATE.search(question + " " + spoken) or mask_display(spoken) != spoken or _SELF.search(question):
        return False
    texts = [f"{p.heading_path}\n{p.text}" for p in passages]
    known = set(re.findall(r"[a-z]+", " ".join(texts).lower())) | _STARTERS
    # a capitalised word (whole, so "US" is one word) that no cited passage holds may be a name
    return figures_supported(spoken, texts) and all(w.lower() in known for w in re.findall(r"\b[A-Z][A-Za-z]*", spoken))


class AnswerCache:
    def __init__(self):
        self._rows: list[tuple[tuple, np.ndarray, str, list[str], str]] = []
        self._lock = threading.Lock()

    def put(self, key: tuple, vector: np.ndarray, spoken: str, cited: list[str], answer_id: str) -> None:
        with self._lock:
            self._rows = [*self._rows, (key, vector, spoken, list(cited), answer_id)][-MAX_ENTRIES:]

    def get(self, key: tuple, vector: np.ndarray, similarity: float) -> dict | None:
        with self._lock:
            rows = [r for r in self._rows if r[0] == key]
        if not rows:
            return None
        score, best = max(((float(r[1] @ vector), r) for r in rows), key=lambda x: x[0])
        return {"spoken": best[2], "cited": best[3], "source": best[4]} if score >= similarity - 1e-6 else None

    def drop(self, answer_id: str) -> None:
        with self._lock:
            self._rows = [r for r in self._rows if r[4] != answer_id]
