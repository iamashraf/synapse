"""Trim a passage to a token budget, keeping the sentences and table rows that share words with the question."""
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache

PASSAGE_TOKEN_CAP = 320
STOPWORDS = frozenset(
    "a an and are at be can do does for from get have how i if in is it me my of on or the there this to what when where which will with you your".split()
)


_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_LIST_NUMBER = re.compile(r"\d+[.)]")
_BLOCK_START = re.compile(r"\s+(?=#{1,6}\s|[-*]\s)")   # a heading or bullet a whitespace collapse ran into the text before it
_TABLE_SEP = re.compile(r"\|(?:\s*:?-+:?\s*\|)+")


@dataclass
class Unit:
    sep: str      # what joined it to the previous unit in the source: " " or "\n"
    text: str
    kind: str     # "sentence", "thead" (header plus separator row) or "row"
    table: int = -1


def _unfold(line: str) -> list[str]:
    """One source line as the lines it had before a provider collapsed its whitespace: each heading, bullet and table row its own."""
    out: list[str] = []
    for part in _BLOCK_START.split(line):
        start, sep = part.find("|"), _TABLE_SEP.search(part)
        if start < 0 or not sep or sep.start() <= start:
            out.append(part)
            continue
        cols = part[start:sep.start()].count("|") - 1
        row = re.compile(r"\s*(\|(?:[^|]*\|){%d})" % cols)
        out += [part[:start], part[start:sep.start()], sep.group()]
        i = sep.end()
        while m := row.match(part, i):
            out.append(m.group(1))
            i = m.end()
        out += _unfold(part[i:])   # a second table in the same section
    return out


def split_units(lines: list[str], count_tokens: Callable[[str], int], max_tokens: int) -> list[Unit]:
    units: list[Unit] = []
    tables = 0
    stripped = [part.strip() for line in lines for part in _unfold(line)]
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


_SUFFIXES = ("s", "es", "d", "ed", "ing", "ly")
_GRADABLE = frozenset({"old", "young", "new", "low", "high", "long", "short", "cheap", "large", "small", "big", "fast"})   # shortcut: -er/-est only for these; "offer" is not "off" + er. Add a word when a question needs it


@lru_cache(maxsize=4096)
def _forms(word: str) -> frozenset[str]:
    """The word and the word with one plain ending taken off; two words meet when their forms share one ("charges" and "charge",
    "signed" and "signing", "monthly" and "month"). Only endings come off, so "apply" does not meet "app", "early" does not meet "ear"
    and "number" does not meet "numb". Not a stemmer."""
    base = word.removesuffix("er").removesuffix("est")
    grade = {base + e for e in ("er", "est")} | {base} if base in _GRADABLE else set()
    bare = {word[:-len(s)] for s in _SUFFIXES if word.endswith(s) and len(word) - len(s) >= (4 if s == "ly" else 3)}
    if word.endswith("ing") and word[:-3] in bare:
        bare.add(word[:-3] + "e")   # "tracing" meets "trace"
    return frozenset({word, *grade, *bare})


_FIGURE = re.compile(r"\d")   # an amount, rate, limit or period: what a fee or limit question asks for


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"\w+", text.lower().replace("%", " percent ")) if w not in STOPWORDS}   # "0%" is said "nought percent"


def trim_passage(text: str, query: str, max_tokens: int, count_tokens: Callable[[str], int]) -> str:
    if count_tokens(text) <= max_tokens:
        return text
    units = split_units(text.split("\n"), count_tokens, 10**9)   # no further splitting: sentences, lines and table rows
    asked = _words(query)
    order = [i for i, u in enumerate(units) if u.kind != "thead"]   # a table header only travels with a row
    forms = {w: _forms(w) for w in asked}
    head = {u.table: _words(u.text) for u in units if u.kind == "thead"}
    seen = {i: set().union(*map(_forms, _words(units[i].text) | head.get(units[i].table, set()))) for i in order}   # a row is read with its header
    has = {i: {w for w, f in forms.items() if f & seen[i]} for i in order}
    df = {w: sum(w in h for h in has.values()) for w in asked}
    score = {i: sum(math.log(1 + len(order) / df[w]) for w in sorted(has[i])) for i in order}   # a word few sentences share counts more than one most share; sorted, so equal sums tie the same way in every process
    figure = {i: bool(_FIGURE.search(units[i].text)) for i in order}
    ranked = sorted((i for i in order if score[i] > 0), key=lambda i: (not figure[i], -score[i], i)) or order   # a matching unit with a figure first; no match: start of the passage
    picked: list[int] = []
    for i in ranked:
        if count_tokens(render_units(units, sorted([*picked, i]))) <= max_tokens:   # one that does not fit leaves room for a smaller one after it
            picked.append(i)
    if picked:
        return render_units(units, sorted(picked))
    words = render_units(units, [ranked[0]]).split()   # the best unit alone is over budget: cut it to fit
    while words and count_tokens(" ".join(words)) > max_tokens:
        words.pop()
    return " ".join(words)
