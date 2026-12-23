"""Trim a passage to a token budget, keeping the sentences and table rows that share words with the question."""
import re
from collections.abc import Callable
from dataclasses import dataclass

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


_SUFFIXES = ("ing", "ed", "er", "es", "ly", "s")   # longest first


def _stem(word: str) -> str:
    """One common suffix off, leaving 3 letters or more, so "old" meets "older" and "fee" meets "fees". Not a full stemmer."""
    return next((word[:-len(s)] for s in _SUFFIXES if word.endswith(s) and len(word) - len(s) >= 3), word)


def _words(text: str) -> set[str]:
    return {_stem(w) for w in re.findall(r"\w+", text.lower()) if w not in STOPWORDS}


def trim_passage(text: str, query: str, max_tokens: int, count_tokens: Callable[[str], int]) -> str:
    if count_tokens(text) <= max_tokens:
        return text
    units = split_units(text.split("\n"), count_tokens, 10**9)   # no further splitting: sentences, lines and table rows
    asked = _words(query)
    order = [i for i, u in enumerate(units) if u.kind != "thead"]   # a table header only travels with a row
    score = {i: len(asked & _words(units[i].text)) for i in order}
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
