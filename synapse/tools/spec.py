"""The typed definition of every tool an agent can call. No worker import, so flow/, studio/, call-state and the
console can all read it. The built-in specs derive from synapse.studio.catalogue; only the rows below are new data."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from synapse import specialists
from synapse.flow.model import Name
from synapse.studio.catalogue import FRONT_DOOR, IMPLS

Kind = Literal["lookup", "bank_action", "session", "memory", "knowledge", "connector", "control"]


class ToolSpec(BaseModel, frozen=True):
    model_config = ConfigDict(extra="forbid")  # a misspelt field fails, never silently defaults

    name: Name
    kind: Kind
    title: Annotated[str, StringConstraints(max_length=60)]
    description: Annotated[str, StringConstraints(max_length=300, pattern=r"^[^\x00-\x1f\x7f]*$")] = ""  # one line, shown to the model
    input: type[BaseModel] | None = None  # None: livekit builds it from the method's signature (built-ins)
    output: type[BaseModel] | None = None  # None: the result is text
    side_effect: Literal["read", "write"]
    confirm: Literal["none", "readback"] = "none"
    min_tier: str
    data_class: Literal["public", "customer_data"]
    timeout_s: float = Field(ge=0.5, le=30)  # the total over all attempts
    retries: int = Field(default=0, ge=0, le=2)
    breaker: str | None = None
    max_calls: int

    @field_validator("min_tier")
    @classmethod
    def _tier(cls, v: str) -> str:
        if v not in specialists.TIERS:
            raise ValueError(f"not one of {specialists.TIERS}")
        return v

    @model_validator(mode="after")
    def _read_only_retries(self):
        if self.retries and self.side_effect != "read":  # a write never runs again without a status check
            raise ValueError("only a read may retry")
        return self


class ToolOutcome(BaseModel, frozen=True):
    status: Literal["ok", "refused", "unavailable", "unknown"]
    reason: str  # a code from synapse/audit/reasons.py, never free text
    data: BaseModel | str | None = None
    attempts: int = 1


CONTROL: frozenset[str] = frozenset({"transfer", "request_human", "end_call"})
_CONTROL_TITLES = {"transfer": "Transfer to another agent", "request_human": "Hand the call to a person", "end_call": "End the call"}
# No call action marks these state-changing, but each one changes the call: verify_caller sets the tier, forget_me deletes data.
_WRITES = frozenset({"verify_caller", "forget_me"})
_PUBLIC = frozenset({"search_knowledge"})
# Seconds, descriptive for now. 10.0 is at or above one call-state (5 s) or memory (10 s) client request; knowledge is
# workers.knowledge.TIMEOUT. It is NOT a bound on a whole tool call: request_freeze, order_replacement_card, forget_me and
# verify_caller wait inside the tool for the caller's answer or a review. A later outer timeout must bound only the client
# requests, or exempt these tools, or it cuts a write mid-confirmation.
TIMEOUTS: dict[str, float] = {**{i.id: 10.0 for i in IMPLS + FRONT_DOOR}, **dict.fromkeys(CONTROL, 10.0), "search_knowledge": 2.5}


def builtin_specs() -> dict[str, ToolSpec]:
    out = {i.id: ToolSpec(
        name=i.id, kind=i.kind, title=i.title, min_tier=i.min_tier, max_calls=i.max_calls, timeout_s=TIMEOUTS[i.id],
        side_effect="write" if i.state_changing or i.id in _WRITES else "read", confirm=i.confirm or "none",
        data_class="public" if i.id in _PUBLIC else "customer_data") for i in IMPLS + FRONT_DOOR}
    # control tools are descriptive only for now: SynapseAgent runs them on step edges
    out |= {n: ToolSpec(name=n, kind="control", title=_CONTROL_TITLES[n], side_effect="write", min_tier="unverified",
                        data_class="customer_data", timeout_s=TIMEOUTS[n], max_calls=1) for n in CONTROL}
    return out
