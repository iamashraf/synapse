"""A call's transcript lines: masked before they are stored, masked again when they are read. Pure: no I/O."""
from collections.abc import Sequence

from synapse.guard import mask_display, mask_output, redact_keypad, redact_secrets

MAX_LINES = 200
MAX_TEXT = 500
_WHO = ("caller", "agent", "person")
def mask(text: str, secrets: Sequence[str] = (), final: bool = True, call_id: str | None = None) -> str:
    """Secrets first (a token with digits must not be half-masked), then the house redactor as the stored call summary
    uses it: any 4+ digit run in digits, number words, doubles or mixed (a PIN, a card's last four) becomes
    [number withheld], then long card numbers are starred. Text that is not final masks every digit and number-word run of any length: a PIN heard in pieces
    ("482", then "4821") must never show a prefix, and it is only ever replaced by a longer or final text. It also masks a year, an amount or an ISO date: failing
    safe costs a masked date, a missed factor costs a leaked one. Idempotent."""
    for s in secrets:
        if s:
            text = text.replace(s, "[removed]")
    if final:
        return mask_display(text, call_id)  # the house masker, also for what the console shows
    return mask_output(redact_keypad(redact_secrets(text), 1))  # still being spoken: every run, like mask_display but from one digit


def add_line(lines: list[dict], who: str, text: str, seq: int, at: str, secrets: Sequence[str] = (), final: bool = True, call_id: str | None = None) -> dict | None:
    """Append one line, newest MAX_LINES kept. A seq at or below the last stored one is a repeat: nothing changes."""
    if who not in _WHO:
        raise ValueError("who must be caller, agent or person")
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
        raise ValueError("seq must be an int >= 0")
    if lines and seq <= lines[-1]["seq"]:
        return None
    line = {"seq": seq, "at": at, "who": who, "text": mask(text, secrets, final, call_id)[:MAX_TEXT], "final": final}  # cut after masking: a half number cannot leak
    lines.append(line)
    del lines[:-MAX_LINES]
    return line


def update_line(lines: list[dict], seq: int, text: str, final: bool, secrets: Sequence[str] = (), call_id: str | None = None) -> str:
    """Replace a non-final line's text with the masked, cut whole string. Returns "missing", "final" (already final),
    "ignored" (masked text shorter than the stored one and not final) or "updated"."""
    line = next((l for l in lines if l["seq"] == seq), None)
    if line is None:
        return "missing"
    if line.get("final", True):
        return "final"
    new = mask(text, secrets, final, call_id)[:MAX_TEXT]  # the whole string each time: a number split over updates is masked as a whole
    if len(new) < len(line["text"]) and not final:
        return "ignored"
    line["text"], line["final"] = new, final
    return "updated"


def mark_truncated(lines: list[dict], seq: int) -> str | None:
    """Mark the line the caller cut off. Returns its `who` when newly marked; None when already marked or absent."""
    for l in lines:
        if l["seq"] == seq:
            if l.get("truncated"):
                return None
            l["truncated"] = True  # old stored lines have no key: they read as False
            return l["who"]
    return None


def view(lines: list[dict], secrets: Sequence[str] = ()) -> list[dict]:
    return [{"at": l["at"], "who": l["who"], "text": mask(l["text"], secrets), "truncated": bool(l.get("truncated")), "final": l.get("final", True)} for l in lines]
