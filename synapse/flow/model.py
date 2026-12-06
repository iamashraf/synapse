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
STATE_KEY = re.compile(r"[a-z][a-z0-9]*(_[a-z0-9]+)*")  # an author state key: lowercase snake, no double underscore
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
MAX_STEPS = 40
MAX_EVENTS = 12
MAX_TOOLS = 12
MAX_BYTES = 65536
MAX_DEPTH = 6
_ON_CAP = 64  # the model bounds the table; the validator's MAX_EVENTS rule reports the overflow by step
MAX_STATE_KEYS = 16
MAX_ROUTES = 8
# Bound of every int state value: default, set and eq literals, node writes, and the `add` reducer, which saturates here.
# Far above any per-call count (MAX_STEPS, max_turns 500), so only a runaway loop reaches it.
INT_CAP = 10_000
# Keys the call record and the position own. An author state key may never take one of these names.
SYSTEM_KEYS = frozenset({"guard_locked", "guard_escalated", "tier", "verified", "ended", "ended_reason", "connector_calls",
                         "fault", "faults", "phase", "step", "seq", "event"})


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
StateKey = Annotated[str, StringConstraints(max_length=32), _matching(STATE_KEY)]
# a state literal: a bool, an int, or an id (never free text, so a state value is never spoken or a prompt)
Literal_ = bool | int | Annotated[str, StringConstraints(max_length=48), _matching(EVENT_ID)]


def _empty(v) -> bool:
    return not v


class _Node(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class StateVar(_Node):
    """One author state key. The validator checks that the default fits the type and the reducer fits the type."""
    type: Literal["bool", "int", "str", "enum"]
    values: list[Label] = Field(default_factory=list, max_length=16, exclude_if=_empty)
    default: Literal_
    reducer: Literal["last", "add", "latch"] = "last"


class Route(_Node):
    """A `when:` route: taken when `key` equals `eq`, or when the bool `key` is true if `eq` is left out."""
    key: StateKey
    eq: Literal_ | None = Field(default=None, exclude_if=lambda v: v is None)
    to: StepId


class _Step(_Node):
    on: dict[EventId, StepId] = Field(default_factory=dict, max_length=_ON_CAP)
    # the fixed line spoken by code when that edge is taken; left out of the canonical form while empty, so a flow
    # without edge lines keeps the hash it was published with
    lines: dict[EventId, LineId] = Field(default_factory=dict, max_length=_ON_CAP, exclude_if=lambda v: not v)
    # schema 2, graph engine only. Each is left out of the canonical form while empty, so a v1 document keeps its hash.
    # set: the state written when the step leaves on that event. when: routes tried in order before `on[event]`.
    set: dict[EventId, dict[StateKey, Literal_]] = Field(default_factory=dict, max_length=_ON_CAP, exclude_if=_empty)
    when: dict[EventId, Annotated[list[Route], Field(min_length=1, max_length=MAX_ROUTES)]] = Field(
        default_factory=dict, max_length=_ON_CAP, exclude_if=_empty)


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


class CallStep(_Step):
    """Hands the call to another flow (a new thread), carrying the named state keys. Its only event is `error`, taken
    when the handoff cannot start. Graph engine only."""
    type: Literal["call"]
    flow: FlowId
    carry: list[StateKey] = Field(default_factory=list, max_length=MAX_STATE_KEYS)


Step = Annotated[SayStep | CollectStep | AgentStep | ConfirmStep | ReviewStep | ActionStep | EndStep | EscalateStep | CallStep,
                 Field(discriminator="type")]


class FlowDoc(_Node):
    # `schema` shadows a BaseModel method, so the attribute is schema_ and the wire name stays "schema"
    model_config = ConfigDict(extra="forbid", strict=True, serialize_by_alias=True)
    schema_: Literal[1, 2] = Field(alias="schema")
    flow: FlowId
    description: Description = ""
    start: StepId
    # schema 2: typed author state; left out of the canonical form while empty
    state: dict[StateKey, StateVar] = Field(default_factory=dict, max_length=MAX_STATE_KEYS, exclude_if=_empty)
    steps: dict[StepId, Step] = Field(min_length=1, max_length=MAX_STEPS)


def graph_only(doc: FlowDoc) -> bool:
    """True when the document uses a schema-2 field. The machine and the worker mirror cannot run these, so only the
    graph engine may run such a document."""
    return bool(doc.state) or any(s.set or s.when or s.type == "call" for s in doc.steps.values())
