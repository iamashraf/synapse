"""A call's transcript lines: masked before they are stored, masked again when they are read. Pure: no I/O."""
from collections.abc import Sequence

from synapse.guard import mask_display, mask_keeping, mask_keeping_numbers, mask_output, redact_keypad, redact_secrets
from synapse.guard.masks import mask_all
from synapse.guard.vocab import Vocab
from synapse.knowledge.escalation import is_iso_date
from synapse.studio import catalogue

MAX_LINES = 200
MAX_TEXT = 500
_WHO = ("caller", "agent", "person")
def kept_numbers(line: dict) -> list[str]:
    """The published numbers an agent line's grounding lists (guard.public_numbers): they stay readable in its text."""
    return (line.get("grounding") or {}).get("public") or []


def mask(text: str, secrets: Sequence[str] = (), final: bool = True, call_id: str | None = None, keep: Sequence[str] = (), vocab: Vocab | None = None) -> str:
    """Secrets first (a token with digits must not be half-masked), then the house redactor as the stored call summary
    uses it: any 4+ digit run in digits, number words, doubles or mixed (a PIN, a card's last four) becomes
    [number withheld], then long card numbers are starred. Text that is not final masks every digit and number-word run of any length: a PIN heard in pieces
    ("482", then "4821") must never show a prefix, and it is only ever replaced by a longer or final text. It also masks a year, an amount or an ISO date: failing
    safe costs a masked date, a missed factor costs a leaked one. `vocab`: the call's policy words (studiopin.call_vocab). Idempotent."""
    for s in secrets:
        if s:
            text = text.replace(s, "[removed]")
    if final:
        return mask_keeping_numbers(text, keep, lambda t: mask_display(t, call_id, vocab=vocab))  # the house masker, also for what the console shows
    return mask_output(redact_keypad(mask_all(redact_secrets(text)), 1))  # still being spoken: every run, like mask_display but from one digit


def mask_grounding(g: dict, secrets: Sequence[str] = ()) -> dict:
    """The grounding object with every string run through mask(), as the line's text is (stored and read). Idempotent."""
    m = lambda k, v: v if k == "effective_date" and is_iso_date(v) else mask(v, secrets) if isinstance(v, str) else v  # noqa: E731  a strict ISO date cannot hide a number; mask() would star it
    return {**g, "sources": [{k: m(k, v) for k, v in s.items()} for s in g.get("sources") or []]}


def add_line(lines: list[dict], who: str, text: str, seq: int, at: str, secrets: Sequence[str] = (), final: bool = True, call_id: str | None = None,
             grounding: dict | None = None, timings: dict | None = None, seg: str | None = None, truncated: bool = False, vocab: Vocab | None = None) -> dict | None:
    """Append one line, newest MAX_LINES kept. A seq at or below the last stored one is a repeat: nothing changes.
    `timings` (seconds only, checked by the route) is kept on a final agent line: the turn that line answered.
    `seg` names the live segment the line ends (its partials share it); `truncated`: the caller cut the line off."""
    if who not in _WHO:
        raise ValueError("who must be caller, agent or person")
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
        raise ValueError("seq must be an int >= 0")
    if lines and seq <= lines[-1]["seq"]:
        return None
    keep = kept_numbers({"grounding": grounding}) if who == "agent" else []
    line = {"seq": seq, "at": at, "who": who, "text": mask(text, secrets, final, call_id, keep, vocab)[:MAX_TEXT], "final": final}  # cut after masking: a half number cannot leak
    if grounding and who == "agent":  # only an agent line is grounded
        line["grounding"] = mask_grounding(grounding, secrets)
    if timings and who == "agent" and final:
        line["timings"] = timings
    if seg:
        line["seg"] = seg
    if truncated:
        line["truncated"] = True
    lines.append(line)
    if (dropped := len(lines) - MAX_LINES) > 0:  # the first stored line carries how many were trimmed before it: a seq gap alone also comes from a failed post
        cut = lines[0].get("cut", 0) + dropped
        del lines[:dropped]
        lines[0]["cut"] = cut
    return line


def update_line(lines: list[dict], seq: int, text: str, final: bool, secrets: Sequence[str] = (), call_id: str | None = None, vocab: Vocab | None = None) -> str:
    """Replace a non-final line's text with the masked, cut whole string. Returns "missing", "final" (already final),
    "ignored" (masked text shorter than the stored one and not final) or "updated"."""
    line = next((l for l in lines if l["seq"] == seq), None)
    if line is None:
        return "missing"
    if line.get("final", True):
        return "final"
    new = mask(text, secrets, final, call_id, vocab=vocab)[:MAX_TEXT]  # the whole string each time: a number split over updates is masked as a whole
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


def sources(line: dict, secrets: Sequence[str] = ()) -> dict:
    """{"sources": [...]} for an agent line that cited documents, else {}: title, heading and date, masked. For staff only;
    no customer route calls this."""
    cited = mask_grounding(line.get("grounding") or {}, secrets)["sources"]
    return {"sources": [{k: s[k] for k in ("document", "heading_path", "effective_date") if k in s} for s in cited]} if cited else {}


def view(lines: list[dict], secrets: Sequence[str] = ()) -> list[dict]:
    """The staff transcript."""
    return [{"seq": l.get("seq"), "at": l["at"], "who": l["who"], "text": mask(l["text"], secrets, keep=kept_numbers(l)), "truncated": bool(l.get("truncated")), "final": l.get("final", True),
             **({"seg": l["seg"]} if l.get("seg") else {}), **person_of(l), **sources(l, secrets)} for l in lines]


def person_of(line: dict) -> dict:
    """{"person": staff id} for a person line call-state named (transcript route), else {}. For staff only."""
    name = (line.get("by") or {}).get("person") if line.get("who") == "person" else None
    return {"person": name} if name else {}


def groundings(lines: list[dict], secrets: Sequence[str] = ()) -> list[dict]:
    """Each grounded agent line's retrieval evidence, oldest first: its seq, status, gate score and cited sources, masked again."""
    return [{"seq": l["seq"], **mask_grounding(l["grounding"], secrets)} for l in lines if l.get("grounding")]


def actor_of(call: dict) -> dict | None:
    """Who is speaking now: the active agent and, from the call's pin, its version. Not pinned: no version (a story gap).
    shortcut: read when the line is stored, not when it was spoken; stamp in the worker if a hand-off ever overtakes a line."""
    name = getattr(call.get("record"), "active", None)
    if not isinstance(name, str):
        return None
    pin = (((call.get("flow") or {}).get("studio") or {}).get("agents") or {}).get(name)
    return {"agent": name, **({"version": pin["version"], "sha256": pin["sha256"]} if pin else {})}


def actors(lines: list[dict]) -> list[dict]:
    return [{"seq": l["seq"], **l["by"]} for l in lines if l.get("by")]


def grants_of(call: dict) -> dict:
    """{agent: {call-state action: {grant, tier}}} of the call's pinned agents."""
    out = {}
    for name, pin in ((((call.get("flow") or {}).get("studio") or {}).get("agents")) or {}).items():
        out[name] = {a: {"grant": g, "tier": (pin.get("action_tiers") or {}).get(a)}
                     for g, body in (pin.get("tools") or {}).items() if (impl := catalogue.get(body.get("impl")))
                     for a in impl.call_actions}
    return out


def tool_results(line: dict, secrets: Sequence[str] = ()) -> list[dict]:
    """[{name, result}] of the line's tool runs that kept a result: the worker already withheld every non-public one
    (workers/common.py shown_result), so a result here is a public tool's or the literal "withheld". Masked like the text."""
    out = []
    for t in (line.get("timings") or {}).get("tools") or []:
        if isinstance(t.get("result"), str):
            keep = [v for v in t.get("public") or [] if not any(s and s in v for s in secrets)]  # a token is never a public value
            out.append({"name": t["name"], "result": mask_keeping(t["result"], keep, lambda x: mask(x, secrets)), **({"public": keep} if keep else {})})
    return out


TIMING_KEYS = ("stt_s", "llm_ttft_s", "tts_ttfb_s")
TOKEN_KEYS = ("input_tokens", "cache_read_tokens", "cache_creation_tokens", "output_tokens")


def turns(lines: list[dict]) -> list[dict]:
    """Each timed agent line's turn, oldest first: its seq, time, timings, token counts and cost (None: not measured).
    Numbers only, never the line's text."""
    return [{"seq": l["seq"], "at": l["at"], "end_of_turn_s": l["timings"].get("end_of_turn_s"),
             "first_audio_s": l["timings"].get("first_audio_s"), "cost_usd": l["timings"].get("cost_usd"),
             **{k: l["timings"].get(k, []) for k in TIMING_KEYS}, **{k: l["timings"].get(k) for k in TOKEN_KEYS},
             "tools": l["timings"].get("tools", []), "model": l["timings"].get("model"),
             "memory_reads": l["timings"].get("memory_reads"), "memory_sources": l["timings"].get("memory_sources", [])}
            for l in lines if l.get("timings")]
