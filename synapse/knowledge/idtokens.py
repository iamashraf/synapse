"""Identifier-shaped tokens (FAKE-SRC-5520, "FAKE SRC 5520"): found in a spoken sentence and in a document's own headings.

No synapse import, so the loader and the answer check can both use it."""
import re
import unicodedata

_DASHES = dict.fromkeys(map(ord, "‐‑‒–—―−﹘﹣－"), "-")
_CAPS = re.compile(r"\b[A-Z][A-Z0-9]*(?:-[A-Za-z0-9]+)+\b")
_ANY_CASE = re.compile(r"\b[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)+\b")   # any case, but only with a digit: "e-mail" and "non-UK" stay free
_SPACED = re.compile(r"\b[A-Z]{2,}(?: [A-Z]{2,})+ \d+\b")   # "FAKE SRC 5520": two caps words then a digit run
_SOURCE = re.compile(r"\b(?:source|ref(?:erence)?)\b[:\s]+(\S+)", re.I)


def normal(text: str) -> str:
    """NFKC, every dash look-alike as '-', whitespace collapsed."""
    return " ".join(unicodedata.normalize("NFKC", text).translate(_DASHES).split())


def canon(token: str) -> str:
    """The token as one comparable string: case-folded, every run of non-alphanumerics a single '-'."""
    return re.sub(r"[\W_]+", "-", normal(token).casefold()).strip("-")


def within(token: str, entry: str) -> bool:
    """A canon token inside a canon entry on whole '-' parts: 'src-552' is not inside 'fake-src-5520'."""
    return f"-{token}-" in f"-{entry}-"


def id_tokens(text: str) -> list[str]:
    t = normal(text)
    has_digit = lambda s: any(c.isdigit() for c in s)
    return [*_CAPS.findall(t), *(x for x in _ANY_CASE.findall(t) if has_digit(x)), *_SPACED.findall(t),
            *(x for x in (m.strip(".,;:!?()[]\"'") for m in _SOURCE.findall(t)) if has_digit(x))]
