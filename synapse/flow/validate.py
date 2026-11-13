"""Flow validation. `validate_structure` checks the graph alone (no catalogue, no prompts); every issue is reported,
not just the first. Pure: the document is never changed."""
from collections import deque
from dataclasses import dataclass

from synapse.flow.model import MAX_EVENTS, CollectStep, FlowDoc, Step

# The events each step type must have a target for. Optional families are in PREFIXES_BY_TYPE.
EVENTS_BY_TYPE: dict[str, frozenset[str]] = {
    "say": frozenset({"ok", "timeout"}),
    "collect": frozenset({"unclear", "timeout"}),  # plus choice_<label> for every option
    "agent": frozenset({"timeout", "max_turns"}),
    "confirm": frozenset({"yes", "no", "unclear", "failed", "timeout"}),
    "action": frozenset({"ok", "refused", "error"}),
    "end": frozenset(),
    "escalate": frozenset(),
}
# Events the type may also emit: `handoff_<agent>` and `confirm_<tool>` are what let `transfer` and a state-changing
# tool exist in an agent step. `choice_<label>` is required, one per option.
PREFIXES_BY_TYPE: dict[str, tuple[str, ...]] = {"collect": ("choice_",), "agent": ("handoff_", "confirm_")}
TERMINAL = frozenset({"end", "escalate"})


@dataclass(frozen=True)
class Issue:
    code: str
    step: str | None
    message: str


@dataclass(frozen=True)
class Report:
    issues: tuple[Issue, ...]

    @property
    def ok(self) -> bool:
        return not self.issues


def required_events(step: Step) -> frozenset[str]:
    extra = frozenset(f"choice_{label}" for label in step.options) if isinstance(step, CollectStep) else frozenset()
    return EVENTS_BY_TYPE[step.type] | extra


def event_allowed(step: Step, event: str) -> bool:
    if event in required_events(step):
        return True
    if isinstance(step, CollectStep):
        return False  # a choice event must name one of its options
    return any(event.startswith(p) and len(event) > len(p) for p in PREFIXES_BY_TYPE.get(step.type, ()))


def _successors(doc: FlowDoc, step_id: str) -> set[str]:
    return {t for t in doc.steps[step_id].on.values() if t in doc.steps}


def _reach(roots: set[str], edges: dict[str, set[str]]) -> set[str]:
    seen, queue = set(roots), deque(roots)
    while queue:
        for nxt in edges.get(queue.popleft(), ()):
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    return seen


def validate_structure(doc: FlowDoc) -> list[Issue]:
    issues: list[Issue] = []

    def add(code: str, step: str | None, message: str) -> None:
        issues.append(Issue(code, step, message))

    if doc.start not in doc.steps:
        add("start_missing", None, f"start step {doc.start} is not a step")
    for sid, step in doc.steps.items():
        if len(step.on) > MAX_EVENTS:
            add("too_many_events", sid, f"{len(step.on)} events, at most {MAX_EVENTS}")
        for event, target in step.on.items():
            if target not in doc.steps:
                add("target_missing", sid, f"event {event} goes to {target}, which is not a step")
            if not event_allowed(step, event):
                add("event_not_allowed", sid, f"a {step.type} step cannot emit {event}")
        for event in sorted(required_events(step) - step.on.keys()):
            add("event_missing", sid, f"a {step.type} step needs a target for {event}")
        targets = set(step.on.values())
        if targets == {sid}:
            add("self_loop", sid, "every exit returns to this step")

    if not any(s.type in TERMINAL for s in doc.steps.values()):
        add("no_terminal", None, "no end or escalate step")

    edges = {sid: _successors(doc, sid) for sid in doc.steps}
    if doc.start in doc.steps:
        reachable = _reach({doc.start}, edges)
        for sid in doc.steps:
            if sid not in reachable:
                add("unreachable", sid, "not reachable from start")
        back: dict[str, set[str]] = {sid: set() for sid in doc.steps}
        for sid, outs in edges.items():
            for t in outs:
                back[t].add(sid)
        can_exit = _reach({s for s, st in doc.steps.items() if st.type in TERMINAL}, back)
        for sid in doc.steps:
            if sid in reachable and sid not in can_exit:
                add("no_exit", sid, "no end or escalate step can be reached from here")

    # a cycle that waits for no one (confirm and action steps only) could spin without the caller or a timeout
    loose = {sid for sid, s in doc.steps.items() if s.type in ("confirm", "action")}
    loose_edges = {sid: edges[sid] & loose for sid in loose}
    for sid in sorted(loose):
        if sid in _reach(loose_edges[sid], loose_edges):
            add("cycle_unbounded", sid, "on a cycle of confirm and action steps with no agent, collect or say")
    return issues
