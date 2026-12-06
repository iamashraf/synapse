"""The flow document: one strict schema. Unknown keys, wrong types and out-of-range values are refused, never coerced.

A flow holds ids and numbers only. The one free-text field, `description`, is for people and is never spoken."""
import re
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

FLOW_ID = re.compile(r"[a-z][a-z0-9_]{0,31}")
STEP_ID = re.compile(r"[a-z][a-z0-9_]{0,23}")
EVENT_ID = re.compile(r"[a-z][a-z0-9_]{0,47}")
NAME_ID = re.compile(r"[a-z][a-z_]{0,31}")  # agent and tool names, as in synapse.prompts.registry
LINE_ID = re.compile(r"[A-Z][A-Z0-9_]{0,31}")  # fixed-line ids
LABEL_ID = re.compile(r"[a-z][a-z0-9_]{0,31}")  # a collect option label; `choice_<label>` must itself be an event id
PHRASE = re.compile(r"[a-z][a-z' ]{0,39}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
MAX_STEPS = 40
MAX_EVENTS = 12
MAX_TOOLS = 12
MAX_BYTES = 65536
MAX_DEPTH = 6
_ON_CAP = 64  # the model bounds the table; the validator's MAX_EVENTS rule reports the overflow by step


def _matching(pattern: re.Pattern[str]) -> AfterValidator:
    def check(v: str) -> str:
        if not pattern.fullmatch(v):  # fullmatch on ASCII classes: no trailing newline, no unicode digits
            raise ValueError(f"does not match {pattern.pattern}")
        return v
    return AfterValidator(check)


def _one_line(v: str) -> str:
    if _CONTROL.search(v):
        raise ValueError("control character")
    return v


FlowId = Annotated[str, StringConstraints(max_length=32), _matching(FLOW_ID)]
StepId = Annotated[str, StringConstraints(max_length=24), _matching(STEP_ID)]
EventId = Annotated[str, StringConstraints(max_length=48), _matching(EVENT_ID)]
Name = Annotated[str, StringConstraints(max_length=32), _matching(NAME_ID)]
LineId = Annotated[str, StringConstraints(max_length=32), _matching(LINE_ID)]
Phrase = Annotated[str, StringConstraints(max_length=40), _matching(PHRASE)]
Label = Annotated[str, StringConstraints(max_length=32), _matching(LABEL_ID)]
Description = Annotated[str, StringConstraints(max_length=200), AfterValidator(_one_line)]


class _Node(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Step(_Node):
    on: dict[EventId, StepId] = Field(default_factory=dict, max_length=_ON_CAP)
    # the fixed line spoken by code when that edge is taken; left out of the canonical form while empty, so a flow
    # without edge lines keeps the hash it was published with
    lines: dict[EventId, LineId] = Field(default_factory=dict, max_length=_ON_CAP, exclude_if=lambda v: not v)


class SayStep(_Step):
    type: Literal["say"]
    line: LineId
    required: bool = False
    timeout_s: int = Field(ge=5, le=120)


class CollectStep(_Step):
    type: Literal["collect"]
    slot: Literal["choice", "verification"]
    options: dict[Label, Annotated[list[Phrase], Field(min_length=1, max_length=6)]] = Field(min_length=2, max_length=6)
    prompt_line: LineId
    tries: int = Field(ge=1, le=5)
    timeout_s: int = Field(ge=5, le=300)


class AgentStep(_Step):
    type: Literal["agent"]
    agent: Name
    tools: list[Name] = Field(default_factory=list, max_length=MAX_TOOLS)
    entry_line: LineId | None = None
    max_turns: int = Field(ge=1, le=500)
    timeout_s: int = Field(ge=5, le=1800)
    # one line the agent sees at step entry; left out of the canonical form while empty, so flows without one keep their hash
    goal: str = Field("", max_length=200, exclude_if=lambda v: not v)


class ConfirmStep(_Step):
    type: Literal["confirm"]
    action: Name
    timeout_s: int = Field(default=120, ge=5, le=300)


class ReviewStep(_Step):
    """A person approves, rejects or edits the pending action before the caller is asked. Call-state opens the review when the
    agent asks for the action and moves the position on the decision; the deadline is `timeout_s`, and nothing defaults to approve."""
    type: Literal["review"]
    action: Name
    timeout_s: int = Field(default=90, ge=30, le=300)


class ActionStep(_Step):
    type: Literal["action"]
    action: Name
    timeout_s: int = Field(ge=5, le=60)


class EndStep(_Step):
    type: Literal["end"]
    line: LineId | None = None


class EscalateStep(_Step):
    type: Literal["escalate"]
    queue: Name
    line: LineId | None = None


Step = Annotated[SayStep | CollectStep | AgentStep | ConfirmStep | ReviewStep | ActionStep | EndStep | EscalateStep,
                 Field(discriminator="type")]


class FlowDoc(_Node):
    # `schema` shadows a BaseModel method, so the attribute is schema_ and the wire name stays "schema"
    model_config = ConfigDict(extra="forbid", strict=True, serialize_by_alias=True)
    schema_: Literal[1] = Field(alias="schema")
    flow: FlowId
    description: Description = ""
    start: StepId
    steps: dict[StepId, Step] = Field(min_length=1, max_length=MAX_STEPS)
