"""The sensitivity policy: the caller-data word lists and identifier classes the guard reads. One policy per deployment (the
name is fixed), versioned and gated like any block. It can add to the code baseline (guard/sensitivity_baseline.py) and
can never remove from it: a class named like a baseline class is refused, and a number below the baseline's floor does not parse."""
import logging
import re
from collections.abc import Mapping
from typing import Literal

from pydantic import Field, model_serializer

from synapse.flow.model import Name
from synapse.guard import names_cue
from synapse.guard import sensitivity_baseline as baseline
from synapse.guard.patterns import INTERNAL_ID
from synapse.guard.slots import Slot, decide
from synapse.guard.vocab import FLOOR_MIN_DIGITS, FLOOR_WINDOW, LITERAL, NEVER_SPEAK, Vocab, one_word, default_policy, compile_vocab as _compile
from synapse.studio.blocks.common import BlockIssue, Strict, Text

Kind = Literal["secret", "personal", "identifier", "public"]
log = logging.getLogger(__name__)
_PREFIX = re.compile(r"[A-Z]{2,6}-")  # two letters and a separator at least: a bare digit run or "C" + digits is a baseline value
_GENERIC = frozenset({"number", "no", "num", "id", "ref", "reference", "code", "identifier"})
_NAME_WORDS = re.compile(r"(?i)(?<![a-z])(?:" + "|".join(baseline.NAME_WORDS) + r")(?![a-z])")


class CueWindow(Strict):
    lines: int = Field(ge=FLOOR_WINDOW["lines"], le=20)  # a policy can only lengthen the window the code keeps
    digit_lines: int = Field(ge=FLOOR_WINDOW["digit_lines"], le=60)
    seconds: int = Field(ge=FLOOR_WINDOW["seconds"], le=300)


class Shape(Strict):
    prefix: str = Field(max_length=8)  # letters the caller must say before the digits; "" for none
    digits: list[int] = Field(min_length=2, max_length=2)  # least and most


class Examples(Strict):
    passes: list[str] = Field(default=[], max_length=8)  # said after the agent asked: must pass
    masks: list[str] = Field(default=[], max_length=8)  # must not pass


class ClassDef(Strict):
    id: Name
    kind: Kind
    title: Text(60)
    labels: list[str] = Field(default=[], max_length=8)  # phrases in the agent's line that open the class
    shape: Shape | None = None
    model_view: Literal["mask", "pass_when_expected", "pass"]
    stored: Literal["mask", "label"]
    examples: Examples | None = None
    speak_issued: bool = False  # an id the system gave the model on a call may be spoken under one of the labels (never one the caller said); speech only

    @model_serializer(mode="wrap")
    def _dump(self, handler):
        out = handler(self)
        if not self.speak_issued:  # absent when off: the hash of every policy published before this field stays the same
            out.pop("speak_issued", None)
        return out


class SensitivityDef(Strict):
    name: Literal["sensitivity"]
    title: Text(60)
    cue_window: CueWindow
    min_digits: int = Field(ge=1, le=FLOOR_MIN_DIGITS)  # a policy can only lower the length that is withheld
    cues: list[str] = Field(max_length=200)  # phrases that name a secret, added to the baseline's
    card_cues: list[str] = Field(max_length=50)
    date_context: list[str] = Field(max_length=100)  # words that let a year after a month stay readable
    id_words: list[str] = Field(max_length=100)  # words that make a year after them an identifier
    classes: list[ClassDef] = Field(max_length=16)


_MSG = {
    "baseline_loosened": "a class has the id of a baseline class, which no policy can redefine",
    "secret_passes": "class {id}: model_view of a secret or personal class must be mask",
    "model_view_inert": "class {id}: model_view pass opens nothing; use pass_when_expected with a shape and a label, or mask",
    "stored_unread": "class {id}: stored is not read; the engine stores the label of a pass_when_expected class and nothing else, so set label there and mask otherwise",
    "kind_downgraded": "a class cannot move from secret or personal to identifier or public",
    "identifier_names_secret": "an identifier's id, title or label names a secret",
    "identifier_card_shape": "an identifier shape must be 3 to 11 digits",
    "identifier_pin_shaped": "an identifier needs a letter prefix the caller says: a digits-only run could be a PIN, an account or a card",
    "identifier_baseline_shape": "the shape can match a customer id, account, card or transaction id",
    "identifier_no_label": "an identifier needs a phrase that names it",
    "shape_invalid": "the shape needs a prefix of 2 to 6 capital letters and a hyphen, and a digit range",
    "class_in_use": "an active tool declares this class: it cannot go, or change its shape or kind",
    "examples_failed": "an example does not pass or mask as stated",
    "literal_invalid": "a phrase is lowercase letters, digits, spaces, hyphens and apostrophes, up to 40 characters",
    "cue_removed": "a cue or id word of the active policy (or the default) is removed: that lets numbers through that were withheld",
    "date_context_added": "a date-context word is added to the active policy (or the default): a year after a month would stay readable",
    "label_too_generic": "a label of one generic word (number, id, ref, code) would open the class for any ask",
    "pass_without_detector": "a class the model sees needs a shape and a label that name it",
    "param_names_secret": "a param named like a secret cannot declare an identifier class",
    "param_shape_mismatch": "the param needs a pattern and a length that fit the class shape",
    "duplicate_entry": "a list or the classes repeat an entry",
    "speak_issued_inert": "class {id}: speak_issued needs an identifier class that is pass_when_expected",
    "speak_issued_label": "class {id}: a label of one word, or one that names an account, card, sort code, PIN, code, security, expiry, document or birth date, can never be spoken",
}
_LISTS = ("cues", "card_cues", "date_context", "id_words")


def compile_vocab(s: SensitivityDef) -> Vocab:
    return _compile(s.model_dump(mode="json"))


def slot_of(c: ClassDef, tool: str, param: str) -> Slot:
    return Slot(c.id, tuple(c.labels), c.shape.prefix, (c.shape.digits[0], c.shape.digits[1]), tool, param)


def declared(tools: Mapping) -> dict[str, list[tuple[str, str]]]:
    """class id -> (tool, param) of every param of the given tool bodies that declares it. Anything that is not an
    http, sql, system or mcp tool declares nothing."""
    out: dict[str, list[tuple[str, str]]] = {}
    for name, td in tools.items():
        spec = getattr(td, td.backend, None) if getattr(td, "backend", "builtin") != "builtin" else None
        for p in getattr(spec, "params", ()):
            if getattr(p, "sensitivity", None):
                out.setdefault(p.sensitivity, []).append((name, p.name))
    return out


def tool_issues(td, active) -> list[BlockIssue]:
    """A param declares only a class the active policy defines as an identifier: never a baseline secret, never one the policy
    keeps masked. With no active policy no class is defined. The param must not be named like a secret, and its own pattern and
    length must fit the class shape, so the tool refuses what the guard would not have let through."""
    classes = {c.id: c for c in active.sensitivity[1].classes if c.kind == "identifier"} if active.sensitivity else {}
    spec = getattr(td, td.backend, None) if td.backend != "builtin" else None
    out = []
    for p in getattr(spec, "params", ()):
        if not p.sensitivity:
            continue
        c = classes.get(p.sensitivity)
        if c is None:
            out.append(BlockIssue("sensitivity_class_unknown", f"{td.backend}.params", "the param names a class the active policy does not define as an identifier"))
            continue
        if _NAME_WORDS.search(p.name.replace("_", " ")):
            out.append(BlockIssue("param_names_secret", f"{td.backend}.params", _MSG["param_names_secret"]))
        lo, hi = c.shape.digits if c.shape else (0, 0)
        fits = bool(p.pattern) and p.max_length >= len(c.shape.prefix) + hi if c.shape else False
        if fits:
            try:
                pat = re.compile(p.pattern)
                bare = _sample(c, lo)[len(c.shape.prefix):]
                probes = (_sample(c, hi + 1), _sample(c, lo - 1), bare, "4111111111111111", "123456789012", "C2001", "ACC-1234", "1234")
                fits = all(pat.fullmatch(_sample(c, n)) for n in range(lo, hi + 1)) and not any(pat.fullmatch(x) for x in probes)
            except re.error:
                fits = False
        if not fits:
            out.append(BlockIssue("param_shape_mismatch", f"{td.backend}.params", _MSG["param_shape_mismatch"]))
    return out


def slots_for(policy: SensitivityDef | None, tools: Mapping) -> tuple[Slot, ...]:
    """The slots a set of tool bodies opens under a policy: each param that declares an identifier class the policy defines
    as pass_when_expected, with a valid shape. A class the policy does not hold (or holds otherwise) opens nothing."""
    if policy is None:
        return ()
    classes = {c.id: c for c in policy.classes if c.kind == "identifier" and c.model_view == "pass_when_expected" and not _shape_issues(c)}
    return tuple(slot_of(classes[cid], t, p) for cid, uses in declared(tools).items() if cid in classes for t, p in uses)


def _names_secret(text: str, vocab: Vocab) -> bool:
    low = text.lower().replace("_", " ")
    return bool(_NAME_WORDS.search(low) or names_cue(low, vocab))


def _shape_issues(c: ClassDef) -> list[str]:
    if c.shape is None:
        return ["shape_invalid"]
    lo, hi = c.shape.digits
    if not 1 <= lo <= hi <= 32:
        return ["shape_invalid"]
    if not c.shape.prefix:
        return ["identifier_pin_shaped"]  # a digits-only run of any length could be a PIN, an account number or a card
    if not _PREFIX.fullmatch(c.shape.prefix):
        return ["shape_invalid"]
    if hi >= 12 or lo < 3:
        return ["identifier_card_shape"]
    if any(INTERNAL_ID.search(_sample(c, n)) for n in range(lo, hi + 1)):  # the customer id, account, card and transaction shapes
        return ["identifier_baseline_shape"]
    return []


def _sample(c: ClassDef, n: int) -> str:
    return c.shape.prefix + "".join(str(1 + i % 9) for i in range(n))


def _example_issues(c: ClassDef, vocab: Vocab, version: str) -> bool:
    """Whether the engine does with this class what its examples say; the class's own sample (least and most digits) must
    pass after an ask and be masked after a secret cue."""
    slot, ask = slot_of(c, "", ""), f"What is your {c.labels[0]}?"
    lo, hi = c.shape.digits
    run = lambda said: decide(said, (slot,), ask, None, vocab, policy_version=version).view is not None  # noqa: E731
    ex = c.examples or Examples()
    return not (all(run(_sample(c, n)) for n in (lo, hi)) and not run(f"my pin is {_sample(c, lo)}") and not run(_sample(c, hi + 1))
                and all(run(t) for t in ex.passes) and not any(run(t) for t in ex.masks))


def validate_sensitivity(s: SensitivityDef, active=None, *, load: bool = False) -> list[BlockIssue]:
    """`active` is the active set the gate reads: the active policy (a class cannot be downgraded) and the active tools (a class
    one of them declares cannot go or change). None: the checks that need no other block (the bundle reader).
    `load`: a policy that is already live. A class the two newer rules (model_view_inert, stored_unread) refuse is logged and kept,
    so a policy published before them keeps its extra cues; every other rule still refuses it."""
    found: list[tuple[str, str]] = []
    vocab = compile_vocab(s)
    for f in _LISTS:
        items = getattr(s, f)
        found += [("literal_invalid", f"{f}[{i}]") for i, w in enumerate(items) if not LITERAL.fullmatch(w)]
        if len(set(items)) != len(items):
            found.append(("duplicate_entry", f))
    base = active.sensitivity[1].model_dump(mode="json") if active is not None and active.sensitivity else default_policy()
    found += [("cue_removed", f"{f}[{w}]"[:60]) for f in ("cues", "card_cues", "id_words") for w in sorted(set(base[f]) - set(getattr(s, f)))]
    found += [("date_context_added", f"date_context[{w}]"[:60]) for w in sorted(set(s.date_context) - set(base["date_context"]))]
    if len({c.id for c in s.classes}) != len(s.classes):
        found.append(("duplicate_entry", "classes"))
    previous = {c.id: c for c in active.sensitivity[1].classes} if active is not None and active.sensitivity else {}
    for i, c in enumerate(s.classes):
        at, bad, newer = f"classes[{i}]", [], []
        if c.id in baseline.CLASSES:
            found.append(("baseline_loosened", at))
            continue
        bad += [("literal_invalid", f"{at}.labels[{j}]") for j, w in enumerate(c.labels) if not LITERAL.fullmatch(w)]
        if c.kind in ("secret", "personal") and c.model_view != "mask":
            bad.append(("secret_passes", f"{at}.model_view"))
        elif c.model_view == "pass":
            newer.append(("model_view_inert", f"{at}.model_view"))
        if c.stored != ("label" if c.model_view == "pass_when_expected" else "mask"):
            newer.append(("stored_unread", f"{at}.stored"))
        if load:
            for code, path in newer:
                log.warning("sensitivity policy %s class %s: %s at %s; kept because it is live, fix it in the next version", s.name, c.id, code, path)
        else:
            bad += newer
        if c.speak_issued and (c.kind != "identifier" or c.model_view != "pass_when_expected"):
            bad.append(("speak_issued_inert", f"{at}.speak_issued"))
        if c.speak_issued and (any(NEVER_SPEAK.search(w) for w in (c.id, c.title, *c.labels)) or any(one_word(w) for w in c.labels)):
            bad.append(("speak_issued_label", f"{at}.speak_issued"))
        if c.model_view != "mask" and (c.shape is None or not c.labels):
            bad.append(("pass_without_detector", at))
        if any(w in _GENERIC for w in c.labels):
            bad.append(("label_too_generic", f"{at}.labels"))
        if (old := previous.get(c.id)) is not None and old.kind in ("secret", "personal") and c.kind in ("identifier", "public"):
            bad.append(("kind_downgraded", at))
        if c.kind == "identifier":
            if not c.labels:
                bad.append(("identifier_no_label", at))
            bad += [(code, f"{at}.shape") for code in _shape_issues(c)]
            if any(_names_secret(t, vocab) for t in (c.id, c.title, *c.labels)):
                bad.append(("identifier_names_secret", at))
            if not bad and _example_issues(c, vocab, ""):
                bad.append(("examples_failed", f"{at}.examples"))
        found += bad
    if active is not None:
        mine = {c.id: c for c in s.classes}
        was = {c.id: c for c in active.sensitivity[1].classes} if active.sensitivity else {}
        for cid in declared({n: td for n, (_, td) in active.tools.items()}):
            new, old = mine.get(cid), was.get(cid)
            if new is None or (old is not None and (new.kind, new.shape) != (old.kind, old.shape)):
                found.append(("class_in_use", f"classes.{cid}"))
    ids = {f"classes[{i}]": c.id for i, c in enumerate(s.classes)}
    return [BlockIssue(code, path, _MSG[code].format(id=ids.get(path.split(".")[0], ""))) for code, path in found]
