"""Guardrail definition: a choice of ids from code tables. It can add to the floor, never loosen it."""
from typing import Literal

from pydantic import Field

from synapse.flow.model import Name
from synapse.guard import floor
from synapse.guard.profile import at_least_as_strict
from synapse.studio.blocks.common import BlockIssue, Strict, Text

MAX_REPLY_SENTENCES = 10


class KnowledgeAnswers(Strict):
    citations: Literal["required"]
    max_passages: int = Field(ge=1, le=6)


class GuardrailDef(Strict):
    name: Name
    title: Text(60)
    screen: Literal["standard", "strict"]
    verdict_gate: Literal["state_changing", "all_actions", "every_turn"]
    extra_masks: list[Name] = Field(max_length=4)
    blocked_topics: list[Name] = Field(max_length=4)
    refusal: Name
    max_reply_sentences: int = Field(ge=1, le=MAX_REPLY_SENTENCES)
    escalate_on: list[Name] = Field(max_length=len(floor.ESCALATIONS))  # like masks and topics: at most the whole table
    knowledge: KnowledgeAnswers


def to_profile(g: GuardrailDef) -> floor.Profile:
    return floor.Profile(g.screen, g.verdict_gate, frozenset(g.extra_masks), frozenset(g.blocked_topics), g.refusal,
                         g.max_reply_sentences, frozenset(g.escalate_on))


_MSG = {
    "mask_unknown": "mask is not in the mask library",
    "topic_unknown": "topic is not in the topic table",
    "refusal_unknown": "refusal is not a known refusal id",
    "escalation_unknown": "escalation is not in the escalation table",
    "duplicate_entry": "list has a repeated entry",
    "loosens_floor": "profile is looser than the floor",
    "citations_not_required": "knowledge answers must require citations",
}


def validate_guardrail(g: GuardrailDef) -> list[BlockIssue]:
    """Revalidates every field against the code tables; also checks the floor a second, independent way."""
    found: list[tuple[str, str]] = []
    for field, table, code in (("extra_masks", floor.MASK_LIBRARY, "mask_unknown"),
                               ("blocked_topics", floor.TOPICS, "topic_unknown"),
                               ("escalate_on", floor.ESCALATIONS, "escalation_unknown")):
        items = getattr(g, field)
        if len(set(items)) != len(items):
            found.append(("duplicate_entry", field))
        found += [(code, f"{field}[{i}]") for i, v in enumerate(items) if v not in table]
    if g.refusal not in floor.REFUSALS:
        found.append(("refusal_unknown", "refusal"))
    if g.knowledge.citations != "required":
        found.append(("citations_not_required", "knowledge.citations"))
    if not at_least_as_strict(to_profile(g), floor.FLOOR):
        found.append(("loosens_floor", ""))
    return [BlockIssue(code, path, _MSG[code]) for code, path in found]
