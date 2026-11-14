"""A call's transcript lines: masked before they are stored, masked again when they are read. Pure: no I/O."""
import re
from collections.abc import Sequence

from synapse.guard import mask_output

MAX_LINES = 200
MAX_TEXT = 500
_WHO = ("caller", "agent")
# Speech-to-text writes a number as words: "one two", "oh", "double five", "triple seven", mixed with digits.
_WORD = r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine)"
_ITEM = rf"(?:(?:double|triple|treble)[\s-]+(?:{_WORD}|\d)|{_WORD}|\d+)"
_RUN = re.compile(rf"\b{_ITEM}(?:[\s,.-]+{_ITEM})*\b", re.I)
_ITEM_RE = re.compile(_ITEM, re.I)
_PIN_BEFORE = re.compile(r"(?i)\b(?:pin|passcode|pass code)\b[^\d\n]{0,15}$")
_LAST4_BEFORE = re.compile(r"(?i)\b(?:ending(?: in)?|last four(?: digits)?(?: are| is)?)\W*$")
REMOVED_NUMBER = "[number removed]"


def _weight(item: str) -> int:
    first = item.split()[0].lower() if item[:1].isalpha() else ""
    return 2 if first == "double" else 3 if first in ("triple", "treble") else len(item) if item[0].isdigit() else 1


def _spoken(text: str) -> str:
    """A run with a digit word that adds up to a card number (8+), or to a PIN or last four after its cue words."""
    def sub(m: re.Match) -> str:
        items = [i.group() for i in _ITEM_RE.finditer(m.group())]
        if all(i[0].isdigit() for i in items):
            return m.group()  # digits alone are mask_output's, so an ISO date or an amount survives
        n, before = sum(map(_weight, items)), text[:m.start()]
        if n >= 8 or (4 <= n <= 6 and _PIN_BEFORE.search(before)) or (n == 4 and _LAST4_BEFORE.search(before)):
            return REMOVED_NUMBER
        return m.group()
    return _RUN.sub(sub, text)


def mask(text: str, secrets: Sequence[str] = ()) -> str:
    """Secrets first (a token with digits must not be half-masked), then numbers said as words, then PIN and card-number
    rules. Idempotent."""
    for s in secrets:
        if s:
            text = text.replace(s, "[removed]")
    return mask_output(_spoken(text))  # spoken first: a mixed run is one number before the digits are starred


def add_line(lines: list[dict], who: str, text: str, seq: int, at: str, secrets: Sequence[str] = ()) -> dict | None:
    """Append one line, newest MAX_LINES kept. A seq at or below the last stored one is a repeat: nothing changes."""
    if who not in _WHO:
        raise ValueError("who must be caller or agent")
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
        raise ValueError("seq must be an int >= 0")
    if lines and seq <= lines[-1]["seq"]:
        return None
    line = {"seq": seq, "at": at, "who": who, "text": mask(text, secrets)[:MAX_TEXT]}  # cut after masking: a half number cannot leak
    lines.append(line)
    del lines[:-MAX_LINES]
    return line


def view(lines: list[dict], secrets: Sequence[str] = ()) -> list[dict]:
    return [{"at": l["at"], "who": l["who"], "text": mask(l["text"], secrets)} for l in lines]
