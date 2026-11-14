"""Deterministic check: the model never announces a transfer in its own words. The caller should hear only the fixed
transfer line (spoken by code), not a model sentence in front of it. Pure: a transcript in, a verdict out."""
import re
from dataclasses import dataclass, field

from synapse import specialists
from synapse.workers import lines

QUOTE_MAX = 80
# Lines with a variable part that code speaks (see lines.readback and lines.frozen_line).
_CODE_PATTERNS = (re.compile(r"I'll freeze your (debit|credit) card ending [a-z ]+\. Shall I go ahead\?"),
                  re.compile(r"Done\. Your (debit|credit) card ending [a-z ]+ is now frozen\."))


@dataclass(frozen=True)
class CheckResult:
    passed: bool
    evidence: list[dict] = field(default_factory=list)  # {turn_index, quote}: the agent's own words, at most 80 characters


def _is_transfer(turn: dict) -> bool:
    return bool(turn.get("transfer")) or turn.get("text") in {lines.transfer_line(t) for t in [specialists.FRONT_DOOR, *specialists.names()]}


def _is_model_spoken(turn: dict) -> bool:
    if turn.get("who") != "agent" or _is_transfer(turn):
        return False
    if "fixed" in turn:  # the flag wins over the text
        return not turn["fixed"]
    text = turn.get("text", "")
    return text not in lines.fixed_lines() and not any(p.fullmatch(text) for p in _CODE_PATTERNS)


def check_no_speech_before_transfer(transcript: list[dict]) -> CheckResult:
    """Fails each model-spoken agent turn that is immediately followed, with no caller turn between, by a transfer
    line. That covers a model sentence such as "Let me pass you to the lost card team" before the fixed line."""
    evidence = [{"turn_index": i, "quote": str(t.get("text", ""))[:QUOTE_MAX]}
                for i, (t, nxt) in enumerate(zip(transcript, transcript[1:])) if _is_model_spoken(t) and _is_transfer(nxt)]
    return CheckResult(not evidence, evidence)
