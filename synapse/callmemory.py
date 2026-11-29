"""The call memory record: one typed record per call, held and written by the call-state service.

It holds no secret and no keypad factor (PIN, card last 4): see docs/decisions/0040-call-memory-record.md."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from synapse.specialists import FRONT_DOOR, TIERS

MAX_ITEMS, MAX_KEY, MAX_VALUE = 20, 40, 200
RECALL_ITEMS, RECALL_ITEM_MAX = 12, 300  # earlier calls and customer facts, one line each (ADR 0100)
SUMMARY_MAX = 800  # about the summariser's 200 output tokens; the service cuts to it after masking (ADR 0083)


class CallMemory(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intent: str = Field("", max_length=200)
    facts: dict[str, str] = Field(default_factory=dict)
    done: list[str] = Field(default_factory=list)
    pending: list[str] = Field(default_factory=list)
    tier: Literal[*TIERS] = "unverified"
    active: str = Field(FRONT_DOOR, max_length=40)
    hops: int = Field(0, ge=0)
    summary: str = Field("", max_length=SUMMARY_MAX)  # the worker's summariser text, masked and cut by the service (ADR 0083)
    recall: list[str] = Field(default_factory=list, max_length=RECALL_ITEMS)  # memory of earlier calls: data, set once at the recall tier

    recalled_facts: int = Field(0, ge=0, le=RECALL_ITEMS)  # counts only, set with `recall` and kept after the call ends: what the call page shows
    recalled_open: int = Field(0, ge=0, le=RECALL_ITEMS)  # earlier calls recalled that left an item pending

    @field_validator("facts")
    @classmethod
    def _facts(cls, v: dict[str, str]) -> dict[str, str]:
        if len(v) > MAX_ITEMS or any(len(k) > MAX_KEY or len(x) > MAX_VALUE for k, x in v.items()):
            raise ValueError("too many facts or a fact too long")
        return v

    @field_validator("done", "pending")
    @classmethod
    def _items(cls, v: list[str]) -> list[str]:
        if any(len(x) > MAX_VALUE for x in v):
            raise ValueError("entry too long")
        return v[-MAX_ITEMS:]  # oldest dropped

    # The service writes these from bank rows, so each write is cut to the limit here instead of failing the action.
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
