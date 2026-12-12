"""Walks a flow through the real machine. `walk` covers every edge with one shortest witness path, so its cost is
edges times steps and it needs no size cap. `all_paths` lists whole paths for small fixture flows only (tests)."""
from collections import deque
from dataclasses import dataclass, replace

from synapse.flow import machine
from synapse.flow.catalogue import Catalogue
from synapse.flow.model import ActionStep, FlowDoc
from synapse.flow.validate import TERMINAL, Issue, event_allowed, required_events


@dataclass(frozen=True)
class WalkResult:
    edges: int
    edges_covered: int
    issues: list[Issue]


class PathLimitExceeded(ValueError):
    pass


def _edges(doc: FlowDoc, sid: str) -> list[tuple[str, str]]:
    """(event, target) for every way out of a step: its `on` table, then each `when` route (schema 2)."""
    step = doc.steps[sid]
    return [*step.on.items(), *((event, r.to) for event, routes in step.when.items() for r in routes)]


def _witnesses(doc: FlowDoc) -> dict[str, list[str]]:
    """The shortest event list from start to each reachable step."""
    return {sid: [event for event, _ in path] for sid, path in _routes(doc).items()}


def _routes(doc: FlowDoc) -> dict[str, list[tuple[str, str]]]:
    """The shortest (event, target) list from start to each reachable step (breadth-first)."""
    paths: dict[str, list[tuple[str, str]]] = {doc.start: []}
    queue = deque([doc.start])
    while queue:
        sid = queue.popleft()
        for event, target in _edges(doc, sid):
            if target in doc.steps and target not in paths:
                paths[target] = [*paths[sid], (event, target)]
                queue.append(target)
    return paths


def walk(doc: FlowDoc, cat: Catalogue) -> WalkResult:
    changing = frozenset(a for t in cat.tools if t.state_changing for a in t.call_actions)
    granted = {t.name: t.call_actions for t in cat.tools}
    witnesses = _routes(doc) if doc.start in doc.steps else {}
    issues: list[Issue] = []
    checked_steps: set[str] = set()
    checked_edges: set[tuple[str, str, str]] = set()
    edges = covered = 0
    for sid in doc.steps:
        for event, target in _edges(doc, sid):
            edges += 1
            if sid not in witnesses:
                issues.append(Issue("edge_unreachable", sid, f"no path from start crosses {event}"))
                continue
            clock, pos = 0.0, machine.start(doc, 0.0)
            try:
                for ev, to in [*witnesses[sid], (event, target)]:
                    clock = pos.deadline_at if ev == "timeout" else clock + 1.0  # the fake clock jumps to a deadline
                    src_id = pos.step
                    pos = machine.apply(doc, pos, ev, clock)
                    if pos.step != to:  # a `when` route: the machine checked the event, the route picks the step
                        pos = replace(pos, step=to, deadline_at=machine.deadline(doc.steps[to], clock))
                    dest = doc.steps[pos.step]
                    if (src_id, ev, to) not in checked_edges:
                        checked_edges.add((src_id, ev, to))
                        src = doc.steps[src_id]  # the confirm covers only the tool it names, not any action it leads to
                        confirmed = (src.type == "confirm" and ev == "yes" and isinstance(dest, ActionStep)
                                     and dest.action in granted.get(src.action, frozenset()))
                        if isinstance(dest, ActionStep) and dest.action in changing and not confirmed:
                            issues.append(Issue("action_entered_unconfirmed", pos.step,
                                                f"{dest.action} changes state and is entered from {src_id} on {ev}"))
                    if pos.step not in checked_steps:
                        checked_steps.add(pos.step)
                        _check_events(doc, pos.step, issues)
                covered += 1
            except machine.Refused as e:
                issues.append(Issue("edge_unreachable", sid, f"the machine refused {event}: {e.reason}"))
    return WalkResult(edges, covered, issues)


def _check_events(doc: FlowDoc, sid: str, issues: list[Issue]) -> None:
    step = doc.steps[sid]
    bad = [e for e in step.on if not event_allowed(step, e)] + sorted(required_events(step) - step.on.keys())
    if bad:
        issues.append(Issue("step_events_wrong", sid, f"a {step.type} step has the wrong events: {', '.join(bad[:5])}"))


def all_paths(doc: FlowDoc, limit: int = 5000) -> list[tuple[str, ...]]:
    """Every start-to-terminal step sequence, each step at most twice. For small fixture flows only: the count can
    grow exponentially, so it raises PathLimitExceeded past `limit`."""
    found: set[tuple[str, ...]] = set()

    def go(path: tuple[str, ...]) -> None:
        step = doc.steps[path[-1]]
        if step.type in TERMINAL:
            found.add(path)
            if len(found) > limit:
                raise PathLimitExceeded(f"more than {limit} paths")
            return
        for target in dict.fromkeys(t for _, t in _edges(doc, path[-1])):
            if target in doc.steps and path.count(target) < 2:
                go((*path, target))

    go((doc.start,))
    return sorted(found)
