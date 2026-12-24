"""Slot-aware caller text: a value of a declared identifier class (an order number) reaches the model for one turn only.

The default for caller text stays the guard's: every run of 4 or more digits is withheld. A slot is an allow-list on top of
that, declared by a tool param and defined by a sensitivity policy class. A run passes only when all of these hold:
the agent's line just before names the class, no line names a secret and no cue window is live, the whole run (number words
included) is the class's digits, the caller said the class's letter prefix, and it is the only such run in the turn.
`decide` returns the masked form (what history, transcript and traces keep, the value replaced by a label such as
"[order ref]") and the view (the same text with the canonical value, for the model's request only)."""
import logging
import re
from dataclasses import dataclass

from synapse.guard import _ITEM_RE, _REPEAT_RE, _RUN, _normalise, cue_state, mask_caller, mask_display, names_cue
from synapse.guard import patterns
from synapse.guard import sensitivity_baseline as baseline
from synapse.guard.vocab import Vocab

log = logging.getLogger(__name__)

_TEENS = {w: str(10 + i) for i, w in enumerate("ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {w: str(2 + i) for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split())}
_WEAK = re.compile(r"(?i)(?<![a-z])(?:code|card)(?![a-z])")  # a weak secret cue: blocks a pass in either line, whatever follows it
_IDENTITY = re.compile("(?i)(?<![a-z])(?:" + "|".join(baseline.CUES["identity"]) + ")(?![a-z])")  # code only: no policy edit reaches it
_SPLIT = re.compile(r"[\s-]+")
_LETTER_GAP, _PREFIX_GAP = r"[\s.\-]{0,2}", r"[^\w]{0,3}"  # between the letters of the prefix, and between it and the digits


@dataclass(frozen=True)
class Slot:
    cls: str  # the policy class id
    labels: tuple[str, ...]  # phrases that name it in the agent's line
    prefix: str  # letters the caller must say before the digits ("ORD-"); "" for none
    digits: tuple[int, int]  # how many digits, least and most
    tool: str  # the tool and param that declare it (for the event only)
    param: str

    @property
    def label(self) -> str:
        return f"[{self.cls.replace('_', ' ')}]"


@dataclass(frozen=True)
class Decision:
    masked: str  # what history, transcript, memory and traces keep
    view: str | None  # what the model is sent this turn; None: the masked form
    events: tuple[dict, ...] = ()  # one per decision: class, tool, param, digits (a count), decision, policy_version; never the value
    slot: Slot | None = None  # on a pass: the slot, and the canonical value the view holds (kept to relabel it in tool-call arguments later)
    value: str = ""


def _digit(word: str) -> str:
    return "0" if word == "oh" else str(patterns.DIGIT_WORDS.index(word))


def canonical(run: str) -> str | None:
    """The digits a run of digits and number words stands for ("forty eight twenty one" is 4821, "double four" is 44,
    "oh" is 0); None when a word does not read as digits ("twenty zero", "hundred"). The closed grammar of guard._ITEM."""
    out = []
    for m in _ITEM_RE.finditer(run):
        item = m.group().lower()
        words = _SPLIT.split(item)
        if item[0].isdigit():
            out.append(item)
        elif _REPEAT_RE.match(item):
            out.append((words[1] if words[1].isdigit() else _digit(words[1])) * (2 if words[0] == "double" else 3))
        elif words[0] in _TEENS:
            out.append(_TEENS[words[0]])
        elif words[0] in _TENS:
            if len(words) == 1:
                out.append(_TENS[words[0]] + "0")
            elif (ones := _digit(words[1])) == "0":
                return None
            else:
                out.append(_TENS[words[0]] + ones)
        else:
            out.append(_digit(words[0]))
    return "".join(out)


def _phrase(words: str) -> str:
    return r"(?<![a-z])" + r"[\s-]+".join(re.escape(w) for w in _SPLIT.split(words)) + r"(?![a-z])"


def _runs(norm: str, slot: Slot) -> list[tuple[int, int, str, bool]]:
    """Every run of the line: (start, end, digits, prefixed), start and end including the said prefix letters."""
    letters = re.sub(r"[^A-Za-z]", "", slot.prefix)
    prefix = re.compile("(?i)(?<![a-z])" + _LETTER_GAP.join(letters) + _PREFIX_GAP + "$") if letters else None
    out = []
    for m in _RUN.finditer(norm):
        said = prefix.search(norm, 0, m.start()) if prefix else None
        out.append((said.start() if said else m.start(), m.end(), canonical(m.group()) or "", bool(said)))
    return out


def _event(slot: Slot | None, digits: int, decision: str, version: str) -> dict:
    return {"class": slot.cls if slot else "", "tool": slot.tool if slot else "", "param": slot.param if slot else "", "digits": digits,
            "decision": decision, "policy_version": version}


@dataclass(frozen=True)
class Block:
    reason: str
    slot: Slot
    count: int


@dataclass(frozen=True)
class Pass:
    span: tuple[int, int]
    slot: Slot
    digits: str


def decide(text: str, slots: tuple[Slot, ...], agent_line: str, call_id: str | None, vocab: Vocab | None = None, *,
           blocked: str | None = None, policy_version: str = "") -> Decision:
    """The one masker for a caller turn that may hold a declared identifier. It steps the call's cue state once, through
    mask_caller. `blocked` names a reason outside the text (a flagged turn, a verification step). Any fault masks the turn."""
    if not slots:
        return Decision(mask_caller(text, call_id, vocab=vocab), None)
    try:
        norm = _normalise(text)
        live = bool(call_id) and cue_state.live(call_id)
        found = _pass(norm, slots, _normalise(agent_line).lower(), vocab, blocked, live)
    except Exception as e:  # only the type is logged, never the text; the turn is masked as before
        log.warning("slot decision failed, the turn is masked: %s", type(e).__name__)
        return Decision(mask_display(text, call_id, vocab=vocab), None, (_event(None, 0, "blocked:error", policy_version),))
    if not isinstance(found, Pass):  # nothing opened, or a block
        event = None if found is None else _event(found.slot, found.count, found.reason, policy_version)
        keep = mask_caller if found is None else mask_display   # a block (an asked-for secret, a flagged turn) never keeps a year
        return Decision(keep(text, call_id, vocab=vocab), None, () if event is None else (event,))
    (start, end), slot, digits, count = found.span, found.slot, found.digits, len(found.digits)
    label = slot.label
    masked = mask_caller(norm[:start] + label + norm[end:], call_id, vocab=vocab)
    if masked.count(label) != 1:  # the masker took the label out: the value is gone from this form already
        return Decision(masked, None, (_event(slot, count, "blocked:error", policy_version),))
    return Decision(masked, masked.replace(label, slot.prefix + digits), (_event(slot, count, "pass", policy_version),), slot, slot.prefix + digits)


def _pass(norm, slots, agent, vocab, blocked, live):
    """None when the turn is of no interest to a slot; a Block, or a Pass with the span of the identifier."""
    slots = tuple({s.cls: s for s in slots}.values())  # one slot per class: two tools may declare it
    named = {s.cls: s for s in slots if any(re.search(_phrase(w), agent) for w in s.labels)}
    runs = [(s, r) for s in slots for r in _runs(norm, s)]
    valid = [(s, r) for s, r in runs if r[3] == bool(s.prefix) and s.digits[0] <= len(r[2]) <= s.digits[1]]
    if not named and not valid:
        return None
    first = next(iter(named.values()), None) or valid[0][0]
    counted = lambda s: max((len(r[2]) for t, r in runs if t is s), default=0)  # noqa: E731
    if len(named) > 1:
        return Block("blocked:ambiguous", first, counted(first))
    if blocked:
        return Block(f"blocked:{blocked}", first, counted(first))
    if any(s.label in norm for s in slots):  # the caller's own words hold the label: a swap could not tell them apart
        return Block("blocked:error", first, counted(first))
    if names_cue(norm, vocab) or _WEAK.search(norm) or _IDENTITY.search(norm):
        return Block("blocked:secret_cue", first, counted(first))
    if names_cue(agent, vocab) or _WEAK.search(agent) or _IDENTITY.search(agent):
        return Block("blocked:agent_secret_cue", first, counted(first))
    if live:
        return Block("blocked:cue_window", first, counted(first))
    if not named:
        return Block("blocked:no_trigger", first, counted(first))
    (slot,) = named.values()
    mine = [r for s, r in valid if s is slot]
    if len(mine) > 1:
        return Block("blocked:ambiguous", slot, counted(slot))
    if not mine:
        return Block("blocked:shape", slot, counted(slot))
    start, end, digits, _ = mine[0]
    return Pass((start, end), slot, digits)
