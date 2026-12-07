"""The publish gate. It recomputes everything from the files at the moment it runs; a stored result is never read."""
import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from synapse.flow import simulate, store
from synapse.flow.catalogue import DEFAULT
from synapse.flow.model import AgentStep, graph_only
from synapse.flow.validate import Issue, validate
from synapse.prompts.registry import PROMPTS_ROOT, system_prompt, system_sha256

# issue code -> the named reason a refusal reports. Anything not listed is a validation failure.
_PROMPT_CODES = frozenset({"agent_prompt_inactive", "prompt_registry_broken"})
_WALK_CODES = frozenset({"edge_unreachable", "action_entered_unconfirmed", "step_events_wrong", "edge_not_covered"})
GRAPH_ENGINE_OFF = ("this flow uses typed state, set, when or a call step. Only the graph engine can run these, and it is "
                    "off: FLOW_EXEC is not set to graph")


def graph_engine_on() -> bool:
    return os.environ.get("FLOW_EXEC") == "graph"


@dataclass(frozen=True)
class GateResult:
    ok: bool
    issues: list[Issue]
    agents: list[dict]  # [{agent, prompt_version, system_sha256}]
    walk: simulate.WalkResult


def reasons_for(issues: Iterable[Issue]) -> tuple[str, ...]:
    codes = {i.code for i in issues}
    named = (("prompt_not_active", codes & _PROMPT_CODES), ("walk_failed", codes & _WALK_CODES),
             ("graph_engine_off", codes & {"graph_engine_off"}), ("compile_failed", codes & {"compile_failed"}),
             ("validation_failed", codes - _PROMPT_CODES - _WALK_CODES - {"graph_engine_off", "compile_failed"}))
    return tuple(name for name, hit in named if hit) or ("validation_failed",)


def check(doc, cat=DEFAULT, *, prompts_root: Path = PROMPTS_ROOT, flows=None) -> list[Issue]:
    """The one document check every flow editor and this gate run: the validator, then for a schema-2 document the LangGraph
    compile check. `flows` resolves call targets (validate). Langgraph is imported only for a schema-2 document, as call-state
    imports this package."""
    issues = list(validate(doc, cat, prompts_root=prompts_root, flows=flows).issues)
    if graph_only(doc):
        from synapse.workers.flow_graph import compile_check
        issues.extend(compile_check(doc).errors)
    return issues


def run(flow: str, version: str, *, root: Path = store.FLOWS_ROOT, prompts_root: Path = PROMPTS_ROOT) -> GateResult:
    """Raises FlowRegistryError when the version file is not what the registry recorded."""
    doc = store.read(flow, version, root)
    issues = check(doc, prompts_root=prompts_root, flows=store.active_docs(root))
    if graph_only(doc) and not graph_engine_on():  # the machine and the worker mirror cannot run set, when or call
        issues.append(Issue("graph_engine_off", None, GRAPH_ENGINE_OFF))
    agents: list[dict] = []
    for name in sorted({s.agent for s in doc.steps.values() if isinstance(s, AgentStep)}):
        try:
            prompt = system_prompt(name, root=prompts_root)  # runs the prompt registry's stored-gate and hash checks
        except Exception as e:  # any registry fault means this agent has no usable active prompt
            issues.append(Issue("prompt_registry_broken", None, f"agent {name}: {str(e)[:120]}"))
            continue
        agents.append({"agent": name, "prompt_version": prompt.version, "system_sha256": system_sha256(prompt)})
    walk = simulate.walk(doc, DEFAULT)
    issues.extend(walk.issues)
    if walk.edges_covered != walk.edges:
        issues.append(Issue("edge_not_covered", None, f"{walk.edges - walk.edges_covered} of {walk.edges} edges have no witness path"))
    return GateResult(not issues, issues, agents, walk)
