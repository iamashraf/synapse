"""The [n] citation marker pattern, and stripping markers from a model answer.

Model output is data: parsed with one bounded pattern, never evaluated.
"""
import re

# At most three numbers, one optional space inside each bracket and after each comma.
MARKER = re.compile(r"\[ ?(\d{1,2}(?:, ?\d{1,2}){0,2}) ?\]")


def _rewrite(text: str, keep) -> str:
    """Replace each marker with keep(numbers): a new marker, or "" to remove it and the space before it."""
    out, pos = [], 0
    for m in MARKER.finditer(text):
        before = text[pos:m.start()]
        numbers = [int(x) for x in m.group(1).split(",")]
        replacement = keep(numbers, m.group(0))
        out += [before.rstrip(" \t") if not replacement else before, replacement]
        pos = m.end()
    out.append(text[pos:])
    return "".join(out)


def strip_markers(text: str) -> str:
    return _rewrite(text, lambda numbers, original: "")
