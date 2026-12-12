"""Trim a passage to a token budget, keeping the sentences and table rows that share words with the question."""
import re
from collections.abc import Callable

from synapse.knowledge.index import STOPWORDS
from synapse.knowledge.passages import render_units, split_units

PASSAGE_TOKEN_CAP = 160


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"\w+", text.lower()) if w not in STOPWORDS}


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
