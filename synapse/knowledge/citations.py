"""Check [n] citation markers in a model answer against the passages it was shown.

Model output is data: parsed with one bounded pattern, never evaluated. The streaming hold-back idea
comes from onyx citation_processor.py and ragflow citation.go, re-implemented without copying.
"""
import re
from collections.abc import Sequence
from dataclasses import dataclass

# At most three numbers, one optional space inside each bracket and after each comma: the longest marker,
# "[ 12, 34, 56 ]", is 14 characters, so every unfinished marker fits the 12-character hold-back window after "[".
MARKER = re.compile(r"\[ ?(\d{1,2}(?:, ?\d{1,2}){0,2}) ?\]")
_PARTIAL = re.compile(r"\[[\d,\s]{0,12}")   # a tail that could still become a marker


@dataclass
class Citations:
    valid: list[int]
    dropped: list[int]
    cited: bool
    text: str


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


def check_citations(answer: str, shown: Sequence[object]) -> Citations:
    valid: set[int] = set()
    dropped: set[int] = set()

    def keep(numbers: list[int], original: str) -> str:
        ok = [n for n in numbers if 1 <= n <= len(shown)]
        valid.update(ok)
        dropped.update(n for n in numbers if n not in ok)
        if len(ok) == len(numbers):
            return original
        return f"[{', '.join(map(str, ok))}]" if ok else ""

    text = _rewrite(answer, keep)
    return Citations(sorted(valid), sorted(dropped), bool(valid), text)


def strip_markers(text: str) -> str:
    return _rewrite(text, lambda numbers, original: "")


def cited_documents(c: Citations, shown: Sequence[dict]) -> list[str]:
    return list(dict.fromkeys(shown[n - 1]["document"] for n in c.valid))


class MarkerHoldback:
    """Release streamed text, holding back a tail that may still become a citation marker."""

    def __init__(self) -> None:
        self._held = ""

    def push(self, chunk: str) -> str:
        text = self._held + chunk
        cut = text.rfind("[")
        if cut != -1 and _PARTIAL.fullmatch(text, cut):
            self._held = text[cut:]
            return text[:cut]
        self._held = ""
        return text

    def flush(self) -> str:
        held, self._held = self._held, ""
        return "" if _PARTIAL.fullmatch(held) else held
