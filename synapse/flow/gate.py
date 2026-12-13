"""The publish gate. It recomputes everything from the files at the moment it runs; a stored result is never read."""
import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from synapse.flow import simulate, store
from synapse.flow.catalogue import Catalogue
from synapse.flow.model import AgentStep, graph_only
from synapse.flow.validate import Issue, validate

# issue code -> the named reason a refusal reports. Anything not listed is a validation failure.
_AGENT_CODES = frozenset({"unknown_agent", "handoff_target_unknown"})
_WALK_CODES = frozenset({"edge_unreachable", "action_entered_unconfirmed", "step_events_wrong", "edge_not_covered"})
GRAPH_ENGINE_OFF = ("this flow uses typed state, set, when or a call step. Only the graph engine can run these, and it is "
                    "off: FLOW_EXEC is not set to graph")


def graph_engine_off_text() -> str:
    """The refusal sentence with the FLOW_EXEC value this process saw, so a host-shell publish shows its own mismatch."""
    return f"{GRAPH_ENGINE_OFF} (seen: {os.environ.get('FLOW_EXEC') or 'unset'})"


def graph_engine_on() -> bool:
    return os.environ.get("FLOW_EXEC") == "graph"


@dataclass(frozen=True)
class GateResult:
    ok: bool
    issues: list[Issue]
    agents: list[str]  # the active agents the flow names
    walk: simulate.WalkResult


def reasons_for(issues: Iterable[Issue]) -> tuple[str, ...]:
    codes = {i.code for i in issues}
    named = (("agent_not_active", codes & _AGENT_CODES), ("walk_failed", codes & _WALK_CODES),
             ("graph_engine_off", codes & {"graph_engine_off"}), ("compile_failed", codes & {"compile_failed"}),
             ("validation_failed", codes - _AGENT_CODES - _WALK_CODES - {"graph_engine_off", "compile_failed"}))
    return tuple(name for name, hit in named if hit) or ("validation_failed",)


def check(doc, cat: Catalogue, *, flows=None) -> list[Issue]:
    """The one document check every flow editor and this gate run: the validator, then the LangGraph compile check for every
    document (call-state runs a v1 flow on the graph too under FLOW_EXEC=graph). `flows` resolves call targets (validate).
    Langgraph is imported here, in the function, as call-state imports this package."""
    issues = list(validate(doc, cat, flows=flows).issues)
    from synapse.workers.flow_graph import compile_check
    issues.extend(compile_check(doc).errors)
    return issues


def check_runnable(doc, cat: Catalogue, root: Path) -> list[Issue]:
    """`check` plus the engine switch: what a version needs to be made active, at publish and at rollback."""
    issues = check(doc, cat, flows=store.active_docs(root))
    if graph_only(doc) and not graph_engine_on():  # the machine and the worker mirror cannot run set, when or call
        issues.append(Issue("graph_engine_off", None, graph_engine_off_text()))
    return issues


def run(flow: str, version: str, cat: Catalogue, *, root: Path = store.FLOWS_ROOT) -> GateResult:
    """`cat` is the studio's flow catalogue: every agent the flow names must be active there. Raises FlowRegistryError when
    the version file is not what the registry recorded."""
    doc = store.read(flow, version, root)
    issues = check_runnable(doc, cat, root)
    agents = sorted({s.agent for s in doc.steps.values() if isinstance(s, AgentStep)} & cat.agents)
    if any(i.code != "graph_engine_off" for i in issues):  # the walk repeats structure faults and means nothing for an unsound graph
        return GateResult(False, issues, agents, simulate.WalkResult(0, 0, []))
    walk = simulate.walk(doc, cat)
    issues.extend(walk.issues)
    if walk.edges_covered != walk.edges:
        issues.append(Issue("edge_not_covered", None, f"{walk.edges - walk.edges_covered} of {walk.edges} edges have no witness path"))
    return GateResult(not issues, issues, agents, walk)
