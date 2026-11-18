"""Extra output masks an admin may choose. The floor masks (account and card numbers, PINs) are `guard.mask_output`."""
import re
from typing import Iterable

PATTERNS: dict[str, re.Pattern[str]] = {
    "sort_code": re.compile(r"\b\d{2}-\d{2}-\d{2}\b"),
    "email": re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"),
    "phone": re.compile(r"(?:\+44|0)\s?\d{3,4}\s?\d{3}\s?\d{3,4}"),
    "ni_number": re.compile(r"\b[A-CEGHJ-PR-TW-Z]{2}\s?\d{2}\s?\d{2}\s?\d{2}\s?[A-D]\b", re.IGNORECASE),
}


def apply_masks(text: str, ids: Iterable[str]) -> str:
    ids = list(ids)
    for i in ids:
        if i not in PATTERNS:
            raise ValueError(f"unknown mask id: {i!r}")
    for i in ids:
        text = PATTERNS[i].sub("[withheld]", text)
    return text
