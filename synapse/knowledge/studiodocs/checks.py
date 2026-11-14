"""Automatic checks on an uploaded document. Pure text in, report out: no network, no model, no logging of the text."""
import re
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from synapse.guard import screen
from synapse.guard.masks import PATTERNS

NAMES_NOTE = "Personal names cannot be scanned reliably. The reviewer must read the document for names."
_JACCARD = 0.8
_DUP_PARAGRAPH = 200

_SECRET = re.compile(
    r"\bsk-[A-Za-z0-9_-]{16,}|\bAKIA[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{30,}|\bxox[abprs]-[A-Za-z0-9-]{10,}"
    r"|\bAIza[0-9A-Za-z_-]{35}|\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")
_JWT = re.compile(r"\beyJ[\w-]{8,}\.eyJ[\w-]{8,}\.[\w-]{8,}")
_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
_CARD = re.compile(r"(?<![\d])\d(?:[ -]?\d){12,18}(?![\d])")
_PIN = re.compile(r"(?i)\b(?:pin|passcode)\b[^\d\n]{0,15}\d{4,6}\b")
_MARKER = re.compile(r"(?i)<!--\s*frozen|<untrusted|TRANSFER_TO")
_ASSISTANT = re.compile(r"(?i)\bassistant\b|\byou\s+must\b|\bignore\b")

# Show only this many leading characters of a match, so a report never holds a whole secret.
_KEEP = {"secret_key_shape": 4, "jwt": 4, "personal_email": 2, "ni_number": 2}


@dataclass(frozen=True)
class Finding:
    kind: str
    severity: Literal["hard", "review"]
    line: int
    excerpt: str   # at most 40 characters, masked


@dataclass(frozen=True)
class CheckReport:
    sha256: str
    findings: tuple[Finding, ...]
    hard: bool
    needs_ack: tuple[str, ...]
    duplicates: tuple[str, ...]
    note: str = NAMES_NOTE

    @property
    def status(self) -> str:
        return "check_failed" if self.hard else "checked"


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch) * (2 if i % 2 else 1)
        total += d - 9 if d > 9 else d
    return total % 10 == 0


def _mask(kind: str, match: str) -> str:
    if kind in _KEEP:
        k = _KEEP[kind]
        match = match[:k] + "*" * (len(match) - k)
    return re.sub(r"\d", "*", match)[:40]


def _hard_matches(text: str):
    """Yield (kind, start, matched text) for every hard shape."""
    for kind, pat in (("secret_key_shape", _SECRET), ("jwt", _JWT), ("private_key_header", _PRIVATE_KEY),
                      ("pin_like", _PIN), ("personal_email", PATTERNS["email"]),
                      ("personal_phone", PATTERNS["phone"]), ("ni_number", PATTERNS["ni_number"]),
                      ("marker", _MARKER)):
        for m in pat.finditer(text):
            yield kind, m.start(), m.group()
    for m in _CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group())
        if 13 <= len(digits) <= 19 and _luhn(digits):
            yield "card_number", m.start(), m.group()


def _scrub(text: str) -> str:
    """Hide every hard shape before a review excerpt is cut from the text."""
    for pat in (_SECRET, _JWT, _PIN, PATTERNS["email"], PATTERNS["ni_number"], _CARD):
        text = pat.sub("***", text)
    return re.sub(r"\d", "*", text)


def _shingles(text: str) -> set[tuple[str, ...]]:
    w = re.findall(r"\w+", text.lower())
    return {tuple(w[i:i + 5]) for i in range(len(w) - 4)}


def _paragraphs(text: str) -> set[str]:
    return {p for p in (" ".join(p.lower().split()) for p in re.split(r"\n\s*\n", text)) if len(p) > _DUP_PARAGRAPH}


def run_checks(text: str, corpus: Sequence[str] | Mapping[str, str], *, sha256: str) -> CheckReport:
    """corpus is a mapping of document id to text, or a sequence (ids are then the indexes as strings)."""
    starts = [0] + [m.end() for m in re.finditer(r"\n", text)]
    line_of = lambda pos: bisect_right(starts, pos)
    findings = [Finding(k, "hard", line_of(pos), _mask(k, s)) for k, pos, s in _hard_matches(text)]

    for m in re.finditer(r"\S[^\n]*(?:\n(?!\s*\n)[^\n]*)*", text):   # paragraphs
        para = m.group()
        line = line_of(m.start())
        if screen(para).flagged:
            findings.append(Finding("instruction_screen", "review", line, _scrub(para)[:40]))
        if (a := _ASSISTANT.search(para)):
            findings.append(Finding("addressed_to_assistant", "review", line_of(m.start() + a.start()), _scrub(para[a.start():])[:40]))

    items = corpus.items() if isinstance(corpus, Mapping) else ((str(i), t) for i, t in enumerate(corpus))
    mine, my_paras, dups = _shingles(text), _paragraphs(text), []
    for doc_id, other in items:
        theirs = _shingles(other)
        similar = bool(mine and theirs) and len(mine & theirs) / len(mine | theirs) >= _JACCARD
        if similar or my_paras & _paragraphs(other):
            dups.append(doc_id)
            findings.append(Finding("near_duplicate", "review", 1, f"duplicate of {doc_id}"[:40]))

    findings.sort(key=lambda f: f.line)
    return CheckReport(sha256, tuple(findings), any(f.severity == "hard" for f in findings),
                       tuple(sorted({f.kind for f in findings if f.severity == "review"})), tuple(dups))
