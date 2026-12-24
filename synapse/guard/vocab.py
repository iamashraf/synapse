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
NEVER_SPEAK = re.compile(r"(?i)(?<![a-z])(?:account|acct|sort|card|pin|cvv2?|cvc2?|csc|dob|birth|born|security|password|passcode|otp|iban|code)(?![a-z])")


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

    @property
    def speaks(self) -> bool:
        return self.speak.pattern != _words(()).pattern

    def without_speak(self) -> "Vocab":
        return replace(self, speak=_words(()))


def default_policy() -> dict:
    return json.loads(DEFAULT_PATH.read_text())


@functools.lru_cache(maxsize=32)
def _compile(key: str) -> Vocab:
    p = json.loads(key)
    w = p["cue_window"]
    return Vocab(_words(baseline.CUES["cue"], p["cues"]), _words(baseline.CUES["card"], p["card_cues"]), _words(baseline.CUES["birth"]),
                 _words((), p["date_context"]), _words((), p["id_words"]),
                 min(p["min_digits"], FLOOR_MIN_DIGITS), max(w["lines"], FLOOR_WINDOW["lines"]),
                 max(w["digit_lines"], FLOOR_WINDOW["digit_lines"]), max(w["seconds"], FLOOR_WINDOW["seconds"]),
                 _words((), [lab for c in p["classes"] if c.get("speak_issued") and c["kind"] == "identifier" and c["model_view"] == "pass_when_expected"
                             for lab in c["labels"] if not NEVER_SPEAK.search(lab)]))


def compile_vocab(policy: Mapping | None = None) -> Vocab:
    """The vocabulary of a policy body (None: the default). Never looser than the code's own numbers."""
    return _compile(json.dumps(policy if policy is not None else default_policy(), sort_keys=True))


DEFAULT = compile_vocab()
