"""The call memory record: one typed record per call, held and written by the call-state service.

It holds no secret and no keypad factor (PIN, card last 4)."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from synapse.tiers import TIERS

MAX_ITEMS, MAX_KEY, MAX_VALUE = 20, 40, 200
RECALL_ITEMS, RECALL_ITEM_MAX = 12, 300
SUMMARY_MAX = 1200


class CallMemory(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intent: str = Field("", max_length=200)
    facts: dict[str, str] = Field(default_factory=dict)
    done: list[str] = Field(default_factory=list)
    pending: list[str] = Field(default_factory=list)
    tier: Literal[*TIERS] = "unverified"
    active: str = Field("", max_length=40)  # set from the flow's start step; empty: no agent (a call with no flow goes to a person)
    hops: int = Field(0, ge=0)
    summary: str = Field("", max_length=SUMMARY_MAX)
    recall: list[str] = Field(default_factory=list, max_length=RECALL_ITEMS)

    recalled_facts: int = Field(0, ge=0, le=RECALL_ITEMS)
    recalled_open: int = Field(0, ge=0, le=RECALL_ITEMS)

    @field_validator("facts")
    @classmethod
    def _facts(cls, v: dict[str, str]) -> dict[str, str]:
        cut = {k[:MAX_KEY]: x[:MAX_VALUE] for k, x in v.items()}
        return dict(list(cut.items())[-MAX_ITEMS:])

    @field_validator("done", "pending")
    @classmethod
    def _items(cls, v: list[str]) -> list[str]:
        return [x[:MAX_VALUE] for x in v][-MAX_ITEMS:]

    @field_validator("recall")
    @classmethod
    def _recall(cls, v: list[str]) -> list[str]:
        return [x[:RECALL_ITEM_MAX] for x in v]

    def set_fact(self, key: str, value: str) -> None:
        self.facts.pop(key[:MAX_KEY], None)
        self.facts[key[:MAX_KEY]] = value[:MAX_VALUE]
        while len(self.facts) > MAX_ITEMS:
            del self.facts[next(iter(self.facts))]

    def set_pending(self, item: str) -> None:
        self.pending = [item[:MAX_VALUE]]

    def finish_pending(self, pending: str, done: str) -> None:
        self.pending = [p for p in self.pending if p != pending[:MAX_VALUE]]
        self.done = [*self.done, done[:MAX_VALUE]][-MAX_ITEMS:]
