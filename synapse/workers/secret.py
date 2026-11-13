"""Cut one spoken secret out of the speech-to-text stream, and read a spoken date of birth by code.

`divert_secret` goes in an agent's `stt_node`: the secret goes to a handler and the session (turn detection, history,
model, traces) sees only a placeholder. Pattern: livekit-agents `Agent.stt_node` (voice/agent.py, Apache-2.0).
Nothing here logs. The parser is a grammar over month names, number words and digits: it never follows text."""
import re
from collections.abc import AsyncIterable, AsyncIterator, Callable
from dataclasses import replace
from datetime import date

from livekit.agents import stt

PLACEHOLDER = "[date of birth]"
_DROPPED = (stt.SpeechEventType.INTERIM_TRANSCRIPT, stt.SpeechEventType.PREFLIGHT_TRANSCRIPT)


class SecretHandlerError(Exception):
    """The handler failed. Raised with no message and no cause: either could carry the secret."""


async def divert_secret(events: AsyncIterable[stt.SpeechEvent], handle: Callable[[str], None],
                        placeholder: str = PLACEHOLDER) -> AsyncIterator[stt.SpeechEvent]:
    async for ev in events:
        if ev.type in _DROPPED:
            continue
        if ev.type == stt.SpeechEventType.FINAL_TRANSCRIPT and ev.alternatives and ev.alternatives[0].text:
            try:
                handle(ev.alternatives[0].text)
            except Exception:
                raise SecretHandlerError() from None
            ev = replace(ev, alternatives=[replace(ev.alternatives[0], text=placeholder, words=None)])
        yield ev


_MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                       "september", "october", "november", "december"], 1)}
_ONES = {w: i for i, w in enumerate(["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
                                     "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen",
                                     "seventeen", "eighteen", "nineteen"])}
_ORDINALS = {w: i for i, w in enumerate(["", "first", "second", "third", "fourth", "fifth", "sixth", "seventh",
                                         "eighth", "ninth", "tenth", "eleventh", "twelfth", "thirteenth",
                                         "fourteenth", "fifteenth", "sixteenth", "seventeenth", "eighteenth",
                                         "nineteenth"])}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
_TENTHS = {"twentieth": 20, "thirtieth": 30}  # ordinal tens
_DAY_WORDS = {**_ONES, **_ORDINALS}  # a day is said "fourteen" or "fourteenth"
_FILLER = {"the", "of", "and"}
_ISO = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_DAY_DIGITS = re.compile(r"(\d{1,2})(?:st|nd|rd|th)?")


def _small(tokens: list[str], words: dict[str, int] = _ONES) -> tuple[int, int] | None:
    """1 to 99 spoken at the start of `tokens`: (value, tokens used). `words` names the units and teens."""
    t = tokens[0] if tokens else ""
    if t in _TENS:
        unit = words.get(tokens[1], 0) if len(tokens) > 1 else 0
        return (_TENS[t] + unit, 2) if 0 < unit < 10 else (_TENS[t], 1)
    if words is _DAY_WORDS and t in _TENTHS:
        return _TENTHS[t], 1
    return (words[t], 1) if words.get(t, 0) > 0 else None


def _day(tokens: list[str]) -> tuple[int, int] | None:
    """A day of the month at the start of `tokens`: digits (with st/nd/rd/th), ordinal words, or cardinal words."""
    if not tokens:
        return None
    if m := _DAY_DIGITS.fullmatch(tokens[0]):
        got = (int(m[1]), 1)
    else:
        got = _small(tokens, _DAY_WORDS)
    return got if got and 1 <= got[0] <= 31 else None


def _year(tokens: list[str]) -> int | None:
    """A year at the start of `tokens`: four digits, 'nineteen eighty eight', 'twenty oh five', 'twenty twenty',
    'two thousand (and) five'. Words after the year are ignored."""
    if not tokens:
        return None
    if re.fullmatch(r"\d{4}", tokens[0]):
        return int(tokens[0])
    if tokens[0] == "two" and tokens[1:2] == ["thousand"]:
        small = _small(tokens[2:])
        return 2000 + (small[0] if small and small[0] < 100 else 0)
    if tokens[0] in ("nineteen", "twenty"):
        base = 1900 if tokens[0] == "nineteen" else 2000
        rest = tokens[1:]
        if rest[:1] in (["oh"], ["zero"]):
            small = _small(rest[1:])
            return base + small[0] if small and 0 < small[0] < 10 else None
        small = _small(rest)
        return base + small[0] if small and small[0] >= 10 else None
    return None


def parse_spoken_dob(text: str, today: date | None = None) -> date | None:
    """A date of birth from speech or typing, or None. Month names are required (or ISO year-month-day): numeric
    slash dates are refused because day and month order is ambiguous. A year runs from 1900 to today."""
    today = today or date.today()
    low = text.lower()
    found: tuple[int, int, int] | None = None
    if m := _ISO.search(low):
        found = int(m[1]), int(m[2]), int(m[3])
    else:
        tokens = re.sub(r"[^\w']+|_", " ", low).split()
        for i, t in enumerate(tokens):
            if t in _MONTHS:
                found = _around(tokens[:i], tokens[i + 1:])
                if found:
                    found = (found[0], _MONTHS[t], found[1])
                    break
    if not found:
        return None
    year, month, day = found
    try:
        d = date(year, month, day)
    except ValueError:
        return None
    return d if 1900 <= year and d <= today else None


def _around(before: list[str], after: list[str]) -> tuple[int, int] | None:
    """(year, day) from the words around a month name: 'March 14 1988' or '14 March 1988'."""
    after = [t for t in after if t not in _FILLER]
    if (day := _day(after)) and (year := _year(after[day[1]:])):
        return year, day[0]
    before = [t for t in before if t not in _FILLER]
    for n in (2, 1):  # the day is the last one or two words before the month
        if len(before) >= n and (day := _day(before[-n:])) and day[1] == n and (year := _year(after)):
            return year, day[0]
    return None
