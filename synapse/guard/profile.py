"""The effective guardrail profile: the stricter of the floor and a stored profile, per control. A profile can only add."""
from dataclasses import replace
from typing import Iterable

from synapse.guard import masks, topics
from synapse.guard.floor import FLOOR, GATE_ORDER, SCREEN_ORDER, Profile


def effective(floor: Profile, profile: Profile) -> Profile:
    return Profile(
        screen=max(floor.screen, profile.screen, key=SCREEN_ORDER.index),
        verdict_gate=max(floor.verdict_gate, profile.verdict_gate, key=GATE_ORDER.index),
        extra_masks=floor.extra_masks | profile.extra_masks,
        blocked_topics=floor.blocked_topics | profile.blocked_topics,
        refusal=profile.refusal,
        max_reply_sentences=min(floor.max_reply_sentences, profile.max_reply_sentences),
        escalate_on=floor.escalate_on | profile.escalate_on,
    )


def at_least_as_strict(a: Profile, b: Profile) -> bool:
    """The refusal id is not ordered, so it is not compared."""
    return (SCREEN_ORDER.index(a.screen) >= SCREEN_ORDER.index(b.screen)
            and GATE_ORDER.index(a.verdict_gate) >= GATE_ORDER.index(b.verdict_gate)
            and a.extra_masks >= b.extra_masks and a.blocked_topics >= b.blocked_topics
            and a.escalate_on >= b.escalate_on and a.max_reply_sentences <= b.max_reply_sentences)


class MaxSentencesCheck:
    """Sentence check: releases the first N sentences and drops the rest."""

    def __init__(self, n: int):
        self._left = n

    def push(self, sentence: str) -> list[str]:
        if self._left <= 0:
            return []
        self._left -= 1
        return [sentence]

    def finish(self) -> list[str]:
        return []


class ExtraMaskCheck:
    def __init__(self, ids: Iterable[str]):
        self._ids = tuple(ids)
        masks.apply_masks("", self._ids)

    def push(self, sentence: str) -> list[str]:
        return [masks.apply_masks(sentence, self._ids)]

    def finish(self) -> list[str]:
        return []


class TopicCheck:
    """Sentence check: the first sentence on a blocked topic becomes the refusal line, and the reply says no more."""

    def __init__(self, blocked: Iterable[str], line: str):
        self._blocked, self.line, self.fired = tuple(blocked), line, False

    def push(self, sentence: str) -> list[str]:
        if self.fired:
            return []
        self.fired = topics.hit(sentence, self._blocked)
        return [self.line if self.fired else sentence]

    def finish(self) -> list[str]:
        return []


def output_checks(profile: Profile) -> list:
    """The checks a guardrail adds to each spoken sentence, from its effective profile (never looser than the floor)."""
    eff = effective(FLOOR, profile)
    return [ExtraMaskCheck(sorted(eff.extra_masks)), TopicCheck(eff.blocked_topics, topics.REFUSAL_LINES[eff.refusal]),
            MaxSentencesCheck(eff.max_reply_sentences)]


# What call-state runs with: the floor plus the escalations the platform always applies. Call-state consumes `escalate_on` of this.
RUNTIME = effective(FLOOR, replace(FLOOR, escalate_on=frozenset({"prompt_injection", "caller_asks_for_person"})))  # request_human is always offered
