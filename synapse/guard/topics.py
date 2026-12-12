"""Blocked topics, by keyword, and the lines said in their place."""
import re
from typing import Iterable

# shortcut: keywords only, a paraphrase gets through; add the observer's TOPIC_SCOPE model check when it must not.
_PATTERNS = {
    "investment_advice": r"invest(?:s|ed|ing|ment|ments)?|(?:buy|sell|own|trade|trading) (?:\w+ )?shares|(?:which|what) shares (?:\w+ ){0,2}(?:buy|sell)|share price|stocks?|crypto\w*|bitcoin",
    "legal_advice": r"sue|suing|lawsuit|lawyer|solicitor|legal (?:advice|action|rights?|claim)s?",
    "tax_advice": r"tax(?:es|able|ation)?(?![- ]free)|declare (?:\w+ ){0,3}income",
    "medical_advice": r"doctor|diagnos\w+|medication|medicine|symptoms?|prescription",
}
_RE = {t: re.compile(rf"(?i)\b(?:{p})\b") for t, p in _PATTERNS.items()}

REFUSAL_LINES = {
    "out_of_scope": "Sorry, that's not something I can help with here.",
    "out_of_scope_cards": "Sorry, I can only help with your cards.",
    "cannot_advise": "Sorry, I'm not able to give advice on that.",
}


def hit(text: str, topics: Iterable[str]) -> bool:
    return any(_RE[t].search(text) for t in topics)
