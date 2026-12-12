"""Closed-set phrase classifier for `collect(choice)`. The caller's words reach a flow decision only through this
function, and its only outputs are an option label or "unclear". No model, no network."""
import re
from functools import lru_cache
from collections.abc import Mapping, Sequence

MAX_CHARS = 200


def _normal(text: str) -> str:
    return " ".join(text.lower().replace("’", "'").split())


@lru_cache(maxsize=512)
def _phrase(phrase: str) -> re.Pattern[str]:
    words = r"\s+".join(re.escape(w) for w in _normal(phrase).split())
    return re.compile(rf"(?<![a-z0-9']){words}(?![a-z0-9'])")


def classify(text: str, options: Mapping[str, Sequence[str]]) -> str:
    if len(text) > MAX_CHARS or "?" in text:
        return "unclear"
    heard = _normal(text)
    hits = [label for label, phrases in options.items() if any(_phrase(p).search(heard) for p in phrases if p.strip())]
    return hits[0] if len(hits) == 1 else "unclear"
