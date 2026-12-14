"""Which shown passages support a sentence the model wrote: code does the attribution the model's [n] markers used to do.

A sentence is cut into clauses. A passage supports a clause when one of its lines (a sentence, a table row or one cell of a row)
is close to the clause in meaning (local bge embedding, cosine), shares most of the clause's content words, and says the same
thing about the words that flip a meaning: not, only, more or less, minimum or maximum, over or under, per month or per year.
A sentence is supported when every clause is. No network and no model call: a clause costs one local embedding. If the embedder
fails nothing is supported (fail closed). The floors were measured by scripts/measure_support.py.
"""
import logging
import re
import threading
from collections.abc import Mapping, Sequence
from functools import lru_cache

import numpy as np

from synapse.knowledge.embed import BgeEmbedder, Embedder, model_dir

log = logging.getLogger(__name__)

MIN_COSINE = 0.74    # the first clause against the closest line of the passage
MIN_OVERLAP = 0.50   # share of the clause's content words found in that line (and its heading)
MIN_TAIL_COSINE = 0.55  # a clause after the first has lost its subject ("but Premier users pay no fee"), so it embeds further from its line; the overlap floor carries it
_WORD = re.compile(r"[a-z0-9£%]+")
_STOP = frozenset("""a an and are as at be been but by can could do does for from get gets had has have how i if in into is it its
may me my no not of on or our so than that the their them then there these they this to up us was we were what when where which
who will with would you your also all any each every more most only other some such too very just""".split())
_CLAUSE = re.compile(r"[,;:]\s+|\s+(?:and|but|or|while|although|whereas|because)\s+")
_MIN_CLAUSE_WORDS = 3  # a shorter fragment ("or savings") cannot be judged alone: it joins the clause before it
_MAX_UNITS = 4096

# Words that flip or bound a meaning. bge barely moves when one changes, so they are compared as sets, never counted as overlap.
_NEGATION = frozenset("no not never none nothing without cannot nor neither nobody nowhere unable".split())
_NOT = _NEGATION | {"free", "waived"}  # "free" says what "no charge" says, and is also a word the line must share
_QUALIFIER = {w: c for c, ws in {
    "only": "only solely", "all": "all every always", "high": "more most higher greater larger",
    "low": "less least lower fewer smaller", "min": "minimum min", "max": "maximum max",
    "over": "over above exceeds exceeding", "under": "under below",
    "month": "month months monthly", "year": "year years yearly annual annually annum",
    "day": "day days daily", "week": "week weeks weekly", "weekend": "weekend weekends saturday saturdays sunday sundays",
    "weekday": "weekday weekdays monday tuesday wednesday thursday friday"}.items() for w in ws.split()}


def _stem(w: str) -> str:
    for suffix in ("ing", "ed", "es", "s"):
        if w.endswith(suffix) and len(w) - len(suffix) >= 3:
            return w[:-len(suffix)]
    return w


def _words(text: str) -> list[str]:
    return _WORD.findall(text.lower().replace("n't", " not").replace("n’t", " not").replace("-free", "free"))  # "interest-free" is one word, not "free"


def content_words(text: str) -> set[str]:
    return {_stem(w) for w in _words(text) if w not in _STOP and w not in _NEGATION and w not in _QUALIFIER and len(w) > 1}  # flip words are compared as sets, not counted


def qualifiers(text: str) -> tuple[bool, frozenset[str]]:
    """(says not, the other meaning-flipping words in canonical form)."""
    words = _words(text)
    return any(w in _NOT for w in words), frozenset(_QUALIFIER[w] for w in words if w in _QUALIFIER)


def same_meaning_words(clause: str, line: str) -> bool:
    """The clause must not add or flip a qualifier the line lacks; a line (a table row) may say more than the clause does."""
    (c_not, c_q), (l_not, l_q) = qualifiers(clause), qualifiers(line)
    return c_not == l_not and c_q <= l_q


def clauses(sentence: str) -> list[str]:
    """The sentence cut at commas and conjunctions; a fragment with too few content words joins its neighbour."""
    out: list[str] = []
    carry = ""
    for part in (c.strip() for c in _CLAUSE.split(sentence)):
        if not part:
            continue
        part = f"{carry} {part}".strip()
        if len(content_words(part)) < _MIN_CLAUSE_WORDS:
            if out:
                out[-1] += f" {part}"
                carry = ""
            else:
                carry = part
        else:
            out.append(part)
            carry = ""
    if carry:
        out.append(carry)
    return out or [sentence]


def _cells(row: str) -> list[str]:
    return [c.strip() for c in row.strip().strip("|").split("|")]


def _lines(passage: Mapping) -> list[tuple[str, str]]:
    """The passage's own lines as (heading, line): each sentence, each table row, and each cell of a row with its column and
    row names, so a short claim is compared with the line that states it and not with a whole table."""
    heading, header, out = str(passage.get("heading_path", "")), None, []
    for line in str(passage.get("text", "")).splitlines():
        if line.lstrip().startswith("|"):
            cells = _cells(line)
            if set(line) <= set("|-: "):
                continue
            if header is None:
                header = cells
                continue
            out.append(" ".join(cells))
            out += [f"{header[j] if j < len(header) else ''} {cells[0]} {cells[j]}" for j in range(1, len(cells))]
        else:
            header = None
            out += [s for s in re.split(r"(?<=[.!?])\s+", line) if s.strip()]
    return [(heading, u) for u in out] or [(heading, str(passage.get("text", "")))]


class SupportMatcher:
    def __init__(self, embedder: Embedder | None = None, *, min_cosine: float = MIN_COSINE, min_overlap: float = MIN_OVERLAP,
                 min_tail_cosine: float = MIN_TAIL_COSINE) -> None:
        self._embedder = embedder
        self.min_cosine, self.min_overlap, self.min_tail_cosine = min_cosine, min_overlap, min_tail_cosine
        self._vectors: dict[str, np.ndarray] = {}
        self._lock = threading.Lock()  # the check may run in a worker thread while another reply's check runs on the loop

    def _embed(self) -> Embedder:
        if self._embedder is None:
            self._embedder = _default_embedder()
        return self._embedder

    def warm_up(self) -> None:
        """Load the embedder and run it once, so the first sentence of a call does not pay for it."""
        with self._lock:
            self._embed().embed(["warm up"])

    def _unit_vectors(self, units: list[str]) -> np.ndarray:
        with self._lock:
            missing = [u for u in dict.fromkeys(units) if u not in self._vectors]
            if missing and len(self._vectors) + len(missing) > _MAX_UNITS:
                self._vectors.clear()  # first, then embed every unit asked for: clearing between lookups would lose lines of this passage
                missing = list(dict.fromkeys(units))
            if missing:
                self._vectors.update(zip(missing, self._embed().embed(missing)))
            return np.vstack([self._vectors[u] for u in units])

    def _clause_vector(self, clause: str) -> np.ndarray:
        with self._lock:
            return self._embed().embed([clause])[0]

    def line_scores(self, clause: str, passage: Mapping, vector: np.ndarray | None = None) -> list[tuple[float, float, bool]]:
        """For each line of the passage: (cosine, content-word overlap, same flip words)."""
        lines = _lines(passage)
        cos = self._unit_vectors([f"{h}: {u}".strip(": ") for h, u in lines]) @ (self._clause_vector(clause) if vector is None else vector)
        words = content_words(clause)
        # the heading counts toward the overlap (it names the subject) but not toward the flip words ("Monthly fee" says nothing about the line)
        return [(float(c), len(words & content_words(f"{h} {u}")) / len(words) if words else 0.0, same_meaning_words(clause, u))
                for c, (h, u) in zip(cos, lines)]

    def _supports(self, clause: str, vector: np.ndarray, passage: Mapping, floor: float) -> bool:
        return any(c >= floor and o >= self.min_overlap and ok for c, o, ok in self.line_scores(clause, passage, vector))

    def match(self, sentence: str, passages: Sequence[Mapping]) -> list[Mapping]:
        """The shown passages that support the sentence, in the order shown; [] when any clause has no support or the embedder fails.

        Judged per clause: a supported head must not carry an invented tail."""
        try:
            hits: list[Mapping] = []
            for n, clause in enumerate(clauses(sentence)):
                vector = self._clause_vector(clause)  # once per clause, not once per passage
                floor = self.min_cosine if n == 0 else self.min_tail_cosine
                found = [p for p in passages if self._supports(clause, vector, p, floor)]
                if not found:
                    return []
                hits += [p for p in found if p not in hits]
            return [p for p in passages if p in hits]
        except Exception as e:  # the type only: the message may hold caller text
            log.warning("support match failed: %s", type(e).__name__)
            return []


@lru_cache(maxsize=1)
def _default_embedder() -> Embedder:
    return BgeEmbedder(model_dir())


@lru_cache(maxsize=1)
def default_matcher() -> SupportMatcher:
    return SupportMatcher()
