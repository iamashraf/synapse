"""The effective guardrail profile: the stricter of the floor and a stored profile, per control. A profile can only add, except the reply sentence cap: the admin sets it."""
from dataclasses import replace
from typing import Callable, Iterable

from synapse.guard import masks, topics
from synapse.guard.floor import ESCALATIONS, FLOOR, GATE_ORDER, SCREEN_ORDER, Profile


def effective(floor: Profile, profile: Profile) -> Profile:
    return Profile(
        screen=max(floor.screen, profile.screen, key=SCREEN_ORDER.index),
        verdict_gate=max(floor.verdict_gate, profile.verdict_gate, key=GATE_ORDER.index),
        extra_masks=floor.extra_masks | profile.extra_masks,
        blocked_topics=floor.blocked_topics | profile.blocked_topics,
        refusal=profile.refusal,
        max_reply_sentences=profile.max_reply_sentences,  # the admin decides the cap; the floor is the masks and the screen
        escalate_on=floor.escalate_on | profile.escalate_on,
    )


def at_least_as_strict(a: Profile, b: Profile) -> bool:
    """The refusal id is not ordered, so it is not compared."""
    return (SCREEN_ORDER.index(a.screen) >= SCREEN_ORDER.index(b.screen)
            and GATE_ORDER.index(a.verdict_gate) >= GATE_ORDER.index(b.verdict_gate)
            and a.extra_masks >= b.extra_masks and a.blocked_topics >= b.blocked_topics
            and a.escalate_on >= b.escalate_on)


class MaxSentencesCheck:
    """Sentence check: releases the first N sentences and drops the rest."""

    def __init__(self, n: int, report: Callable[[str], None] | None = None):
        self._left, self._report = n, report

    def push_clause(self, head: str) -> list[str]:
        return [head] if self._left > 0 else []  # counted once, when the rest of its sentence arrives

    def push(self, sentence: str) -> list[str]:
        if self._left <= 0:
            if self._report:  # the rule id only, once a reply
                self._report("reply_capped")
                self._report = None
            return []
        self._left -= 1
        return [sentence]

    def finish(self) -> list[str]:
        return []


class ExtraMaskCheck:
    def __init__(self, ids: Iterable[str], report: Callable[[str], None] | None = None):
        self._ids, self._report = tuple(ids), report
        masks.apply_masks("", self._ids)

    def push(self, sentence: str) -> list[str]:
        out = masks.apply_masks(sentence, self._ids)
        if self._report and out != sentence:  # that a mask fired, never what it hid
            self._report("reply_masked")
            self._report = None
        return [out]

    def finish(self) -> list[str]:
        return []


class TopicCheck:
    """Sentence check: the first sentence on a blocked topic becomes the refusal line, and the reply says no more."""

    def __init__(self, blocked: Iterable[str], line: str, report: Callable[[str], None] | None = None):
        self._blocked, self.line, self.fired, self._report = tuple(blocked), line, False, report
        self._head = ""

    def push_clause(self, head: str) -> list[str]:
        if not self._blocked or self.fired:
            return self.push(head)
        self._head = head  # the whole sentence is refused, so none of it is said before the rest is judged
        return []

    def push(self, sentence: str) -> list[str]:
        if self.fired:
            return []
        sentence, self._head = self._head + sentence, ""
        self.fired = topics.hit(sentence, self._blocked)
        if self.fired and self._report:
            self._report("topic_blocked")
        return [self.line if self.fired else sentence]

    def finish(self) -> list[str]:
        return []


def output_checks(profile: Profile, report: Callable[[str], None] | None = None) -> list:
    """The checks a guardrail adds to each spoken sentence, from its effective profile (never looser than the floor).
    `report` hears a rule id (topic_blocked, reply_masked, reply_capped) the first time a check acts in a reply."""
    eff = effective(FLOOR, profile)
    return [ExtraMaskCheck(sorted(eff.extra_masks), report), TopicCheck(eff.blocked_topics, topics.REFUSAL_LINES[eff.refusal], report),
            MaxSentencesCheck(eff.max_reply_sentences, report)]


# What call-state runs with: the floor plus the escalations the platform always applies. Call-state consumes `escalate_on` of this.
RUNTIME = effective(FLOOR, replace(FLOOR, escalate_on=frozenset({"prompt_injection", "caller_asks_for_person"})))  # request_human is always offered
OFFERED_ESCALATIONS = ESCALATIONS - RUNTIME.escalate_on  # the always-on ones change nothing, so a guardrail author is not offered them
