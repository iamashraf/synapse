"""Trim a passage to a token budget, keeping the sentences and table rows that share words with the question."""
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache

PASSAGE_TOKEN_CAP = 160
STOPWORDS = frozenset(
    "a an and are at be can do does for from get have how i if in is it me my of on or the there this to what when where which will with you your".split()
)


_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_LIST_NUMBER = re.compile(r"\d+[.)]")


@dataclass
class Unit:
    sep: str      # what joined it to the previous unit in the source: " " or "\n"
    text: str
    kind: str     # "sentence", "thead" (header plus separator row) or "row"
    table: int = -1


def split_units(lines: list[str], count_tokens: Callable[[str], int], max_tokens: int) -> list[Unit]:
    units: list[Unit] = []
    tables = 0
    stripped = [line.strip() for line in lines]
    i = 0
    while i < len(stripped):
        line = stripped[i]
        if not line:
            i += 1
        elif line.startswith("|"):
            j = i
            while j < len(stripped) and stripped[j].startswith("|"):
                j += 1
            head = 2 if j - i >= 2 and set(stripped[i + 1]) <= set("|:- ") else 1
            units.append(Unit("\n", "\n".join(stripped[i:i + head]), "thead", tables))
            units += [Unit("\n", row, "row", tables) for row in stripped[i + head:j]]
            tables += 1
            i = j
        else:
            parts = _SENTENCE_END.split(line)
            if len(parts) > 1 and _LIST_NUMBER.fullmatch(parts[0]):
                parts[:2] = [f"{parts[0]} {parts[1]}"]
            pieces = [piece for part in parts for piece in _split_long(part, count_tokens, max_tokens)]
            units += [Unit("\n" if k == 0 else " ", piece, "sentence") for k, piece in enumerate(pieces)]
            i += 1
    return units


def _split_long(sentence: str, count_tokens: Callable[[str], int], max_tokens: int) -> list[str]:
    if count_tokens(sentence) <= max_tokens:
        return [sentence]
    pieces, words = [], []
    for word in sentence.split():
        if words and count_tokens(" ".join([*words, word])) > max_tokens:
            pieces.append(" ".join(words))
            words = []
        words.append(word)
    return [*pieces, " ".join(words)]


def render_units(units: list[Unit], picked: list[int]) -> str:
    """Join the picked units; a passage holding table rows repeats that table's header."""
    out: list[str] = []
    have = {units[j].table for j in picked if units[j].kind == "thead"}
    for j in picked:
        u = units[j]
        if u.kind == "row" and u.table not in have:
            head = next(x for x in units if x.kind == "thead" and x.table == u.table)
            out += ["\n", head.text] if out else [head.text]
            have.add(u.table)
        out += [u.sep, u.text] if out else [u.text]
    return "".join(out)


_SUFFIXES = ("s", "es", "d", "ed", "ing")
_GRADABLE = frozenset({"old", "young", "new", "low", "high", "long", "short", "cheap", "large", "small", "big", "fast"})   # shortcut: -er/-est only for these; "offer" is not "off" + er. Add a word when a question needs it


@lru_cache(maxsize=4096)
def _forms(word: str) -> frozenset[str]:
    """The word and its one-step plain forms ("charges" with "charge", "old" with "older"). The passage side is never changed, so "apply"
    does not meet "app" and "number" does not meet "numb". Not a stemmer."""
    base = word.removesuffix("er").removesuffix("est")
    grade = {base + e for e in ("er", "est")} | {base} if base in _GRADABLE else set()
    return frozenset({word, *grade, *(word + s for s in _SUFFIXES), *(word[:-len(s)] for s in _SUFFIXES if word.endswith(s) and len(word) - len(s) >= 3)})


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"\w+", text.lower()) if w not in STOPWORDS}


def trim_passage(text: str, query: str, max_tokens: int, count_tokens: Callable[[str], int]) -> str:
    if count_tokens(text) <= max_tokens:
        return text
    units = split_units(text.split("\n"), count_tokens, 10**9)   # no further splitting: sentences, lines and table rows
    asked = _words(query)
    order = [i for i, u in enumerate(units) if u.kind != "thead"]   # a table header only travels with a row
    forms = {w: _forms(w) for w in asked}
    seen = {i: _words(units[i].text) for i in order}
    has = {i: {w for w, f in forms.items() if f & seen[i]} for i in order}
    df = {w: sum(w in h for h in has.values()) for w in asked}
    score = {i: sum(math.log(1 + len(order) / df[w]) for w in has[i]) for i in order}   # a word few sentences share counts more than one most share
    ranked = sorted((i for i in order if score[i] > 0), key=lambda i: (-score[i], i)) or order   # no match: start of the passage
    picked: list[int] = []
    for i in ranked:
        if count_tokens(render_units(units, sorted([*picked, i]))) > max_tokens:
            break
        picked.append(i)
    if picked:
        return render_units(units, sorted(picked))
    words = render_units(units, [ranked[0]]).split()   # the best unit alone is over budget: cut it to fit
    while words and count_tokens(" ".join(words)) > max_tokens:
        words.pop()
    return " ".join(words)
