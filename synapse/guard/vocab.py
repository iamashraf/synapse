"""The caller-text vocabulary: the baseline (code) plus a sensitivity policy's word lists (data), built into the regexes the
guard reads. The default is the baseline and sensitivity_default.json, which is what the guard used before the lists moved."""
import functools
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from synapse.guard import sensitivity_baseline as baseline

DEFAULT_PATH = Path(__file__).with_name("sensitivity_default.json")
LITERAL = re.compile(r"[a-z0-9][a-z0-9 '\-]{0,39}")  # a phrase in a policy list: no regex, so the gate can reason about every one
FLOOR_MIN_DIGITS, FLOOR_WINDOW = 4, {"lines": 4, "digit_lines": 12, "seconds": 30}  # a policy may only tighten these
# A label that names a secret never lets an issued id be spoken, whatever a policy says: the gate refuses it and the speech check ignores it.
NEVER_SPEAK = re.compile(r"(?i)(?<![a-z])(?:account|acct|sort|card|pin|cvv2?|cvc2?|csc|dob|birth|born|security|password|passcode|otp|iban|code"
                         r"|expiry|expires?|memorable|passport|insurance|licen[cs]e|national)(?![a-z])")


def one_word(label: str) -> bool:
    """A label of one word ("the", "case") would match ordinary speech: a class that speaks issued ids needs two words or more."""
    return len(re.split(r"[\s-]+", label.strip())) < 2


def label_key(name: str) -> str:
    """A field name and a label compare alike: "order_number", "Order-Number" and "order number" are one."""
    return " ".join(re.split(r"[\s_-]+", name.strip().lower()))


def _literal(phrase: str) -> str:
    return r"[\s-]{0,3}".join(re.escape(w) for w in re.split(r"[ \-]+", phrase))


def _words(fragments, phrases=()) -> re.Pattern:
    alts = [*fragments, *(_literal(p) for p in phrases)]
    return re.compile(r"(?i)(?<![a-z])(?:" + "|".join(alts) + r")(?![a-z])" if alts else r"(?!)")


@dataclass(frozen=True)
class Vocab:
    cue: re.Pattern
    card_cue: re.Pattern
    birth: re.Pattern
    date_context: re.Pattern
    id_word: re.Pattern
    min_digits: int
    lines: int
    digit_lines: int
    seconds: float
    speak: re.Pattern = _words(())  # labels of the classes that opt in to speaking an id the system issued (speak_issued); matches nothing by default
    issuing: tuple[tuple[frozenset[str], re.Pattern], ...] = ()  # per opted class: its label_keys and the whole value it issues, the digits in group 1

    @property
    def speaks(self) -> bool:
        return self.speak.pattern != _words(()).pattern

    def without_speak(self) -> "Vocab":
        return replace(self, speak=_words(()), issuing=())


def default_policy() -> dict:
    return json.loads(DEFAULT_PATH.read_text())


def _issuing(c: Mapping):
    """(label keys, value pattern) of an opted class; None when no label is left or its digits are never 4 to 7 (the speech rule's range)."""
    lo, hi = max(c["shape"]["digits"][0], 4), min(c["shape"]["digits"][1], 7)
    if not c["labels"] or lo > hi:
        return None
    return frozenset(label_key(lab) for lab in c["labels"]), re.compile(re.escape(c["shape"]["prefix"]) + rf"([0-9]{{{lo},{hi}}})")


@functools.lru_cache(maxsize=32)
def _compile(key: str) -> Vocab:
    p = json.loads(key)
    base = default_policy()
    for f in ("cues", "card_cues", "id_words"):  # a pinned policy adds words, it never drops the default's: carried text is masked at least as much
        p[f] = [*p[f], *(x for x in base[f] if x not in p[f])]
    w = p["cue_window"]
    speaking = [{**c, "labels": [lab for lab in c["labels"] if not NEVER_SPEAK.search(lab) and not one_word(lab)]} for c in p["classes"]
                if c.get("speak_issued") and c["kind"] == "identifier" and c["model_view"] == "pass_when_expected" and c.get("shape")]
    return Vocab(_words(baseline.CUES["cue"], p["cues"]), _words(baseline.CUES["card"], p["card_cues"]), _words(baseline.CUES["birth"]),
                 _words((), p["date_context"]), _words((), p["id_words"]),
                 min(p["min_digits"], FLOOR_MIN_DIGITS), max(w["lines"], FLOOR_WINDOW["lines"]),
                 max(w["digit_lines"], FLOOR_WINDOW["digit_lines"]), max(w["seconds"], FLOOR_WINDOW["seconds"]),
                 _words((), [lab for c in speaking for lab in c["labels"]]), tuple(i for c in speaking if (i := _issuing(c))))


def compile_vocab(policy: Mapping | None = None) -> Vocab:
    """The vocabulary of a policy body (None: the default). Never looser than the code's own numbers."""
    return _compile(json.dumps(policy if policy is not None else default_policy(), sort_keys=True))


DEFAULT = compile_vocab()
