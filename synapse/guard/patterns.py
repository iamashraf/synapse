"""The one place the number, PIN, digit-word and id patterns live. The speech check, the stored-text mask and the trace
exporter all use these; nothing else defines them."""
import re

DIGIT_WORDS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
_WORD = r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)"

PIN = re.compile(r"(?i)(\b(?:pin|passcode)\b[^\d\n]{0,15})\d{4,6}\b")
# 8 to 19 digits, spaces or dashes between. An ISO date (2026-11-13) is never part of a match: not at its start, and not
# from inside it (the lookbehinds stop a match that would start at the month or the day).
NUMBER = re.compile(r"(?<!\d{4}-)(?<!\d{4}-\d{2}-)\b(?!\d{4}-\d{2}-\d{2}\b)\d(?:[ -]?\d){7,18}\b")
DIGIT_WORD_RUN = re.compile(rf"(?i)\b{_WORD}(?:[\s,-]+{_WORD}){{7,}}\b")
INTERNAL_ID = re.compile(r"\b(?:CARD|ACC|TXN|DSP)-[0-9A-Z]+(?:-[0-9A-Z]+)*\b|\bC\d{4}\b")


def is_digit_word(token: str) -> bool:
    t = token.lower()
    return t.isdigit() or t == "oh" or t in DIGIT_WORDS


def say_digits(digits: str) -> str:
    """'8823' becomes 'eight eight two three'."""
    return " ".join(DIGIT_WORDS[int(d)] for d in digits)


def last4_of_words(run: str) -> str:
    """The last four words of a digit-word run, lower case."""
    return " ".join(re.findall(r"[A-Za-z]+", run)[-4:]).lower()
