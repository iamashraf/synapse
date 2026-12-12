"""The position machine: the one place that decides every transition of a flow. Pure functions over a frozen
`Position`; the clock is passed in. Call-state, the simulator, both engines and the console all use this module."""
from dataclasses import dataclass, replace

from synapse.flow.model import AgentStep, FlowDoc, Step

MAX_TRANSITIONS = 200
TIMEOUT_GRACE_S = 0.5  # a timer that fires slightly early still counts
NO_DEADLINE_S = 10**9  # a step without a timeout keeps a finite, JSON-safe deadline that nothing ever acts on


@dataclass(frozen=True)
class Position:
    """Plain data, JSON-safe. (The worker's own view of it is PositionView.)"""

    step: str
    entered_at: float
    deadline_at: float
    turns: int
    transitions: int
    effects_done: bool


class Refused(Exception):
    """`reason` is a fixed code: event_not_in_step, too_many_transitions, not_due or unknown_step."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _step(doc: FlowDoc, step_id: str) -> Step:
    step = doc.steps.get(step_id)
    if step is None:
        raise Refused("unknown_step")
    return step


def _deadline(step: Step, now: float) -> float:
    return now + getattr(step, "timeout_s", NO_DEADLINE_S)


def start(doc: FlowDoc, now: float) -> Position:
    return Position(doc.start, now, _deadline(_step(doc, doc.start), now), 0, 0, False)


def apply(doc: FlowDoc, pos: Position, event: str, now: float) -> Position:
    step = _step(doc, pos.step)
    target = step.on.get(event)
    if target is None:
        raise Refused("event_not_in_step")
    if event == "timeout" and now < pos.deadline_at - TIMEOUT_GRACE_S:
        raise Refused("not_due")
    if pos.transitions >= MAX_TRANSITIONS:
        raise Refused("too_many_transitions")
    return Position(target, now, _deadline(_step(doc, target), now), 0, pos.transitions + 1, False)


def rearm(doc: FlowDoc, pos: Position, now: float) -> Position:
    """The same position with a fresh window: after a restart, when the clock has begun again."""
    return replace(pos, entered_at=now, deadline_at=_deadline(_step(doc, pos.step), now))


def turn(doc: FlowDoc, pos: Position, now: float, cap: int | None = None) -> tuple[Position, str | None]:
    """A caller turn: counts it and restarts the step's timeout. The second item is "max_turns" once the count
    passes the step's limit, or `cap` (the agent's own) when smaller; the caller then applies that event."""
    step = _step(doc, pos.step)
    moved = replace(pos, turns=pos.turns + 1, deadline_at=_deadline(step, now))
    over = isinstance(step, AgentStep) and moved.turns > (step.max_turns if cap is None else min(step.max_turns, cap))
    return moved, "max_turns" if over else None


def due(doc: FlowDoc, pos: Position, now: float) -> str | None:
    step = _step(doc, pos.step)
    return "timeout" if "timeout" in step.on and now >= pos.deadline_at else None


def deadline_in(pos: Position, now: float) -> float:
    return max(0.0, pos.deadline_at - now)


def start_line(doc: FlowDoc) -> str | None:
    """The fixed line spoken when the call starts: the start step's entry_line."""
    return getattr(_step(doc, doc.start), "entry_line", None)


def entry_line(doc: FlowDoc, step_id: str, event: str) -> str | None:
    """The fixed line spoken when `event` is taken from `step_id`. One rule: the edge's own line wins; when the edge
    has none, the target step's entry_line (if it has one) is spoken instead. Never both."""
    step = _step(doc, step_id)
    if event not in step.on:
        raise Refused("event_not_in_step")
    return step.lines.get(event) or getattr(_step(doc, step.on[event]), "entry_line", None)
