"""Extra output masks an admin may choose. The floor masks (account and card numbers, PINs) are `guard.mask_output`."""
import re
from typing import Iterable

PATTERNS: dict[str, re.Pattern[str]] = {
    "sort_code": re.compile(r"\b\d{2}-\d{2}-\d{2}\b"),
    "email": re.compile(r"[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63}){1,8}"),  # bounded: no backtracking blow-up on long input
    "phone": re.compile(r"(?<![\d+])(?:\+44|0)\s?\d{3,4}\s?\d{3}\s?\d{3,4}(?!\d)"),
    "ni_number": re.compile(r"\b[A-CEGHJ-PR-TW-Z]{2}\s?\d{2}\s?\d{2}\s?\d{2}\s?[A-D]\b", re.IGNORECASE),
}

_SEP = r"(?:\.|\s{1,3}dot\s{1,3})"  # speech-to-text writes "@" as "at" and "." as "dot"
_LABEL = r"[A-Za-z0-9-]{1,63}"
# Not choosable per agent (PATTERNS is the floor's mask library and its sha): mask_all alone applies it. A dotted domain is
# required, so "at 5 pm" and "meet me at the station" stay; "look at example.com" is masked (it reads as local at domain).
SPOKEN_EMAIL = re.compile(rf"(?<![\w.])\w{{1,32}}(?:{_SEP}\w{{1,32}}){{0,4}}\s{{1,3}}at\s{{1,3}}{_LABEL}(?:{_SEP}{_LABEL}){{0,5}}{_SEP}[A-Za-z]{{2,10}}(?![\w-])", re.IGNORECASE)


def mask_all(text: str) -> str:
    """The whole library: the one place every shown or stored text hides these values. An agent's own extra masks (speech) are a subset."""
    return SPOKEN_EMAIL.sub("[withheld]", apply_masks(text, PATTERNS))


def apply_masks(text: str, ids: Iterable[str]) -> str:
    ids = list(ids)
    for i in ids:
        if i not in PATTERNS:
            raise ValueError(f"unknown mask id: {i!r}")
    for i in ids:
        text = PATTERNS[i].sub("[withheld]", text)
    return text
