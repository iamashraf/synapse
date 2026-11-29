"""Compiles a flow document into a LangGraph StateGraph. Every edge comes from the document's `on` table. A step that
waits for the caller has an `__enter` node (the effect) and a `__wait` node (only `interrupt()`), so a resume never
repeats an effect. The state holds the step, the event and a counter: no conversation text."""
import hashlib
import importlib.metadata
import json
from collections.abc import Awaitable, Callable
from typing import Literal, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt

from synapse.flow.machine import Refused
from synapse.flow.model import FlowDoc, Step

# Does the step's effect and returns the event of a non-waiting step that has an `on` table, else None.
EnterFn = Callable[[str, dict], Awaitable[str | None]]


class FlowState(TypedDict):
    step: str
    event: str | None
    seq: int


REVIEW_EVENTS = Literal["approved", "edited", "rejected", "timeout"]  # a review step resumes on one of these, from call-state only


def is_waiting(step: Step) -> bool:
    return step.type in ("agent", "collect", "confirm", "review") or (step.type == "say" and step.required)


def route(step_id: str, on: dict[str, str]) -> Callable[[FlowState], str]:
    """The router returns the event; the edge's path map turns it into the target node."""
    def choose(state: FlowState) -> str:
        if state["event"] not in on:
            raise Refused("event_not_in_step")
        return state["event"]
    return choose


def graph_target(doc: FlowDoc, step: str, event: str) -> str | None:
    """The step the graph's own router picks for this event, or None when it refuses."""
    on = doc.steps[step].on
    try:
        return on[route(step, on)({"step": step, "event": event, "seq": 0})]
    except Refused:
        return None


async def _no_effects(step_id: str, state: dict) -> str | None:
    return None


def compile_flow(doc: FlowDoc, effects: EnterFn | None = None) -> StateGraph:
    """`effects=None` compiles the same shape with stubs that do nothing, to check a flow compiles."""
    enter = effects or _no_effects
    graph = StateGraph(FlowState)
    graph.add_edge(START, f"{doc.start}__enter")
    for sid, step in doc.steps.items():
        waiting = is_waiting(step)

        async def enter_node(state: FlowState, sid: str = sid, waiting: bool = waiting) -> dict:
            event = await enter(sid, dict(state))
            return {"step": sid, "event": None if waiting else event, "seq": state["seq"] + 1}

        graph.add_node(f"{sid}__enter", enter_node)
        source = f"{sid}__enter"
        if waiting:
            if step.type == "review":
                # a person's decision: the resume value is checked against the closed list (a bad one raises and saves
                # nothing, so the engine holds the call); the payload is ids only, never the action's arguments
                def wait_node(state: FlowState, sid: str = sid) -> dict:
                    return {"event": interrupt({"step": sid, "review": True}, response_schema=REVIEW_EVENTS)}
            else:
                def wait_node(state: FlowState, sid: str = sid) -> dict:
                    return {"event": interrupt({"step": sid})}

            graph.add_node(f"{sid}__wait", wait_node)
            graph.add_edge(source, f"{sid}__wait")
            source = f"{sid}__wait"
        if step.on:
            graph.add_conditional_edges(source, route(sid, step.on), {e: f"{t}__enter" for e, t in step.on.items()})
        else:
            graph.add_edge(source, END)
    return graph


def build(doc: FlowDoc, effects: EnterFn | None = None) -> CompiledStateGraph:
    return compile_flow(doc, effects).compile(checkpointer=InMemorySaver())


def structure_digest(doc: FlowDoc) -> str:
    """Hash of the compiled graph's shape and the langgraph version: it changes when either changes."""
    graph = compile_flow(doc)
    edges = [[s, "", t] for s, t in graph.edges]
    edges += [[s, e, t] for s, branches in graph.branches.items() for b in branches.values() for e, t in b.ends.items()]
    shape = {"langgraph": importlib.metadata.version("langgraph"), "nodes": sorted(graph.nodes), "edges": sorted(edges)}
    return hashlib.sha256(json.dumps(shape, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
