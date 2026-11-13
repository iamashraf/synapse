"""Fake demo data for the voice-authentication tests: the demo customers' dates of birth, and the patterns that look
for them in a store. No livekit or fastapi import: scripts and the call-state service can import it.

The dates are fake. Test code must never print one (assert on booleans and on `scan` results)."""
import re
from collections.abc import Mapping, Sequence
from datetime import date

DEMO_DOBS: dict[str, date] = {"C1001": date(1988, 3, 14), "C1002": date(1991, 11, 2)}

_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December"]
_ORD = ["", "first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth", "eleventh",
        "twelfth", "thirteenth", "fourteenth", "fifteenth", "sixteenth", "seventeenth", "eighteenth", "nineteenth",
        "twentieth", "twenty first", "twenty second", "twenty third", "twenty fourth", "twenty fifth", "twenty sixth",
        "twenty seventh", "twenty eighth", "twenty ninth", "thirtieth", "thirty first"]
_ONES = ["", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]
_TEENS = ["ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_SEP = r"[\s-]+"


def _words(rx: str) -> str:
    """A phrase of words as a pattern: any run of spaces or hyphens between them."""
    return _SEP.join(rx.split())


def _year_words(y: int) -> tuple[str, list[str]]:
    """A year spoken as (head, tail words): 1988 -> ("nineteen", ["eighty", "eight"]); 1905 -> ("nineteen",
    ["(?:oh|zero)", "five"]); 2000 -> ("twenty", ["hundred"])."""
    century, rest = divmod(y, 100)
    head = _TEENS[century - 10] if century < 20 else _TENS[century // 10]
    if rest == 0:
        return head, ["hundred"]
    if rest < 10:
        return head, ["(?:oh|zero)", _ONES[rest]]
    if rest < 20:
        return head, [_TEENS[rest - 10]]
    return head, [w for w in (_TENS[rest // 10], _ONES[rest % 10]) if w]


def dob_patterns(d: date, *, strict: bool = False) -> list[re.Pattern[str]]:
    """Patterns for `d` written or spoken. `strict` (raw stores: Langfuse JSON, logs, binary files, where a bare number
    collides with a token count or a latency) keeps full dates and multi-word spoken forms. The default (transcript,
    history and model-request text) adds the day with its month, bare ordinals, a year's first words and the bare year."""
    month, day, y = _MONTHS[d.month - 1], d.day, d.year
    suffix = r"(?:st|nd|rd|th)?"
    ordinal = _words(_ORD[day])
    head, tail = _year_words(y)
    full_year = _words(" ".join([head, *tail]))
    strict_set = [
        rf"\b{y}-0?{d.month}-0?{day}\b",
        rf"\b0?{d.month}/0?{day}/{y}\b",
        rf"\b0?{day}/0?{d.month}/{y}\b",
        rf"\b{month}\s+0?{day}{suffix},?\s+{y}\b",
        rf"\b0?{day}{suffix}\s+(?:of\s+)?{month},?\s+{y}\b",
        rf"\b{month}{_SEP}(?:the{_SEP})?{ordinal}\b",
        rf"\b{ordinal}{_SEP}of{_SEP}{month}\b",
        rf"\b{full_year}\b",
    ]
    if strict:
        return [re.compile(p, re.I) for p in strict_set]
    extra = [
        rf"\b{month}\s+0?{day}{suffix}\b",
        rf"\b{ordinal}\b",
        rf"\b{y}\b",
    ]
    if len(tail) == 2:  # "nineteen eighty", "eighty eight"
        extra += [rf"\b{head}{_SEP}{tail[0]}\b", rf"\b{_words(' '.join(tail))}\b"]
    return [re.compile(p, re.I) for p in strict_set + extra]


def scan(blobs: Mapping[str, str | bytes], patterns: Sequence[re.Pattern[str]]) -> dict[str, list[int]]:
    """Store name -> indexes of the patterns that match it. Bytes decode as latin-1. An empty dict means clean."""
    found: dict[str, list[int]] = {}
    for name, blob in blobs.items():
        text = blob.decode("latin-1") if isinstance(blob, bytes) else blob
        if hits := [i for i, p in enumerate(patterns) if p.search(text)]:
            found[name] = hits
    return found
