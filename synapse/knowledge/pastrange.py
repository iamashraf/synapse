"""Which period a past-period question is about, from its words. Pure: the date is given (UTC, contract v0.4 E19), never read here."""
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime

_YEAR = r"(?:19|20)\d{2}"   # a run such as 1500 is an amount, not a year
_BEFORE_LAST = re.compile(r"\byear before last\b", re.IGNORECASE)
_YEAR_BEFORE = re.compile(rf"\byear before ({_YEAR})\b", re.IGNORECASE)
_BEFORE = re.compile(rf"\bbefore ({_YEAR})\b", re.IGNORECASE)
_LAST_YEAR = re.compile(r"\blast year\b", re.IGNORECASE)
_AMOUNT = r"(?!\s*(?:pounds?|dollars?|euros?|gbp|usd|eur|quid|bucks|per|a|an)\b)"   # "in 2000 pounds" is an amount
_YEARS = re.compile(rf"\b(?:in|during|of|from|to|until|between|and|the)\s+({_YEAR})\b{_AMOUNT}", re.IGNORECASE)   # a year needs a cue word: a bare 4-digit number is an amount
_SINCE = re.compile(rf"\bsince\s+({_YEAR})\b{_AMOUNT}", re.IGNORECASE)
_FRAME = re.compile(r"\b(?:was|were|did|had|used to|back in|charged|cost|changed?|changes|differ\w*|applied|took|said|between)\b", re.IGNORECASE)   # a year counts only in a question framed in the past
_LIFE = re.compile(rf"\b(?:born|opened|joined|started|registered|signed up|moved|(?:customer|member|client)\s+since)\b[^,.;?!]*?\b{_YEAR}\b", re.IGNORECASE)   # the caller's own dates are no period
_OLD = re.compile(r"\b(?:previous|used to|back in|before the change)\b|\bold(?:\s+\w+){0,3}?\s+(?:fees?|rates?|table|prices?|charges?|terms|editions?|versions?|policy)\b", re.IGNORECASE)


@dataclass(frozen=True)
class PastRange:
    """A question about the past. start and end are inclusive UTC dates; None is open. Both None: "before now", no period named."""
    start: date | None = None
    end: date | None = None


def utc_today() -> date:
    return datetime.now(UTC).date()


def _year(y: int) -> PastRange:
    return PastRange(date(y, 1, 1), date(y, 12, 31))


def past_range(text: str, today: date) -> PastRange | None:
    """None when the question is not about the past."""
    if _BEFORE_LAST.search(text):
        return _year(today.year - 2)
    if m := _YEAR_BEFORE.search(text):
        return _year(int(m.group(1)) - 1)
    if m := _BEFORE.search(text):
        return PastRange(None, date(int(m.group(1)) - 1, 12, 31))
    if _LAST_YEAR.search(text):
        return _year(today.year - 1)
    if _FRAME.search(text):
        text = _LIFE.sub(" ", text)
        if years := [y for y in map(int, _YEARS.findall(text)) if y < today.year]:
            return PastRange(date(min(years), 1, 1), date(max(years), 12, 31))
        if (m := _SINCE.search(text)) and int(m.group(1)) < today.year:
            return PastRange(date(int(m.group(1)), 1, 1), None)
    return PastRange() if _OLD.search(text) else None
