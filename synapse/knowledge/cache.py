"""Semantic answer cache for public knowledge. In memory, per process.

An answer gets in only from a turn the worker marked clean (no caller data, no tool result), on a call that is not verified,
with public passages only, and only when its words can be traced to those passages."""
import re
import threading
import time
from collections.abc import Sequence

import numpy as np

from synapse.guard import mask_display
from synapse.knowledge.answers import figures_supported

MAX_ENTRIES = 256   # shortcut: in memory, oldest dropped first and a linear scan; a shared store when there is more than one replica
_SELF = re.compile(r"\b(i am|i'?m|my name|this is|it'?s me|speaking|called)\b|\d", re.I)
TTL_S = 86400   # a cached answer is served for a day at most, then the model answers again
_WORD = re.compile(r"[a-z]+(?:'[a-z]+)?|\d+(?:[.,]\d+)*")
_NUMBER_WORDS = frozenset("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
                          "eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand million".split())
_NEGATION = frozenset("not no never none neither nor without cannot cant isnt arent dont doesnt didnt wont wouldnt shouldnt couldnt "
                      "havent hasnt hadnt wasnt werent".split())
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


def lexical_signature(question: str) -> tuple[frozenset, tuple, frozenset]:
    """What a small embedder scores as near-identical but a caller hears as another question: figures, negations, names.

    A name is a capitalised word that does not open the sentence ("I" excepted); speech to text often drops case, so this is a floor."""
    low = question.lower().replace("\u2019", "'")
    words = _WORD.findall(low)
    figures = frozenset(w for w in words if w[0].isdigit() or w in _NUMBER_WORDS)
    negations = tuple(sorted(w.replace("'", "") for w in words if w.replace("'", "") in _NEGATION or w.endswith("n't")))   # counted: a second "not" flips it back
    names = frozenset(w.lower() for w in re.findall(r"(?<=[a-z,] )[A-Z][A-Za-z]+", question) if w != "I")
    return figures, negations, names


class AnswerCache:
    def __init__(self, ttl_s: float = TTL_S, clock=time.monotonic):
        self._rows: list[tuple[tuple, np.ndarray, str, list[str], str, tuple, float]] = []
        self._lock = threading.Lock()
        self._ttl, self._clock = ttl_s, clock

    def put(self, key: tuple, vector: np.ndarray, spoken: str, cited: list[str], answer_id: str, question: str) -> None:
        with self._lock:
            self._rows = [*self._rows, (key, vector, spoken, list(cited), answer_id, lexical_signature(question), self._clock())][-MAX_ENTRIES:]

    def get(self, key: tuple, vector: np.ndarray, similarity: float, question: str) -> dict | None:
        """The nearest stored answer at `similarity` or more, if it is fresh and its question has the same figures, negations and names."""
        now, signature = self._clock(), lexical_signature(question)
        with self._lock:
            self._rows = [r for r in self._rows if now - r[6] < self._ttl]
            rows = [r for r in self._rows if r[0] == key and r[5] == signature]
        if not rows:
            return None
        score, best = max(((float(r[1] @ vector), r) for r in rows), key=lambda x: x[0])
        return {"spoken": best[2], "cited": best[3], "source": best[4]} if score >= similarity - 1e-6 else None

    def drop(self, answer_id: str) -> None:
        with self._lock:
            self._rows = [r for r in self._rows if r[4] != answer_id]
