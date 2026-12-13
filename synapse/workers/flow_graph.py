"""Compiles a flow document into a LangGraph StateGraph. Every edge comes from the document's `on` table. A step that
waits for the caller has an `__enter` node (the effect) and a `__wait` node (only `interrupt()`), so a resume never
repeats an effect. The state holds the step, the event and a counter: no conversation text.

A schema-2 document (synapse.flow.model.graph_only) compiles to a typed state instead: the fixed system keys plus each
author key as channel `v__<name>`, with its reducer. `set` is the delta of the node that emits the event, `when` routes
are conditional edges, and every node's writes are checked, because LangGraph does not type-check writes."""
import hashlib
import importlib.metadata
import inspect
import json
import operator
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import interrupt
from pydantic import Field, TypeAdapter, ValidationError

from synapse.flow.machine import Refused
from synapse.flow.model import INT_CAP, SYSTEM_KEYS, CallStep, FlowDoc, Route, StateVar, Step, graph_only
from synapse.flow.validate import Issue

# Does the step's effect and returns the event of a non-waiting step that has an `on` table, else None. Async, or sync
# with compile_flow(sync=True).
EnterFn = Callable[[str, dict], Awaitable[str | None]] | Callable[[str, dict], str | None]


class FlowState(TypedDict):
    step: str
    event: str | None
    seq: int


# The typed state of a schema-2 document. Flow nodes write only step, event, seq and author keys; the rest belong to
# call-state and are here so a graph reads one state shape.
SYSTEM_STATE: dict[str, Any] = {
    "step": str, "event": str | None, "seq": int, "phase": str | None, "tier": str, "verified": bool, "ended": bool,
    "ended_reason": str | None, "guard_locked": bool, "guard_escalated": bool, "connector_calls": int, "fault": str | None,
    "faults": int}
assert set(SYSTEM_STATE) == SYSTEM_KEYS
FLOW_WRITES = ("step", "event", "seq")
_BASE = {"bool": bool, "int": int, "str": str}


def capped_add(a: int, b: int) -> int:
    """The `add` reducer, saturating at +-INT_CAP: a counter in a loop stops at the bound instead of growing without end."""
    return max(-INT_CAP, min(INT_CAP, a + b))


_REDUCERS = {"add": capped_add, "latch": operator.or_}
_BOUNDED_INT = Annotated[int, Field(ge=-INT_CAP, le=INT_CAP)]
HANDOFF = "handoff"  # a call step's effect returns this once the next flow has started: this graph ends


class WriteRefused(ValueError):
    """A node wrote a key it may not write, or a value that does not fit the key's declared type."""


def channel(key: str) -> str:
    return f"v__{key}"


def _base_type(var: StateVar) -> Any:
    return Literal[tuple(var.values)] if var.type == "enum" else _BASE[var.type]


def state_schema(doc: FlowDoc) -> type:
    """A runtime TypedDict: LangGraph reads it with get_type_hints(include_extras=True), so an Annotated reducer becomes
    a reducing channel."""
    author = {channel(k): Annotated[_base_type(v), _REDUCERS[v.reducer]] if v.reducer in _REDUCERS else _base_type(v)
              for k, v in doc.state.items()}
    return TypedDict(f"FlowState_{doc.flow}", {**SYSTEM_STATE, **author})


def initial_state(doc: FlowDoc) -> dict:
    return {"step": doc.start, "event": None, "seq": 0, **{channel(k): v.default for k, v in doc.state.items()}}


def checked_writes(doc: FlowDoc, fn: Callable) -> Callable:
    """Wraps a node so every key it writes is a flow-writable key and every value fits that key's type (strict: True is
    not an int). The wrapper has no annotation, so LangGraph gives it the graph's full state."""
    adapters = {k: TypeAdapter(SYSTEM_STATE[k]) for k in FLOW_WRITES} | {
        channel(k): TypeAdapter(_BOUNDED_INT if v.type == "int" else _base_type(v)) for k, v in doc.state.items()}

    def check(out: Any) -> Any:
        for key, value in out.items():
            adapter = adapters.get(key)
            if adapter is None:
                raise WriteRefused(f"{key}: a flow step may not write this key")
            try:
                adapter.validate_python(value, strict=True)
            except ValidationError:
                raise WriteRefused(f"{key}: the value does not fit the declared type") from None
        return out

    if inspect.iscoroutinefunction(fn):
        async def node(state):
            return check(await fn(state))
    else:
        def node(state):
            return check(fn(state))
    return node


def _delta(step: Step, event: str | None) -> dict:
    return {channel(k): v for k, v in step.set.get(event, {}).items()} if event is not None else {}


def _label(event: str, r: Route) -> str:
    if r.eq is None:
        return f"{event} if {r.key}"
    return f"{event} if {r.key}={str(r.eq).lower() if isinstance(r.eq, bool) else r.eq}"


def _matches(state: dict, r: Route) -> bool:
    got = state.get(channel(r.key))
    return got is True if r.eq is None else (type(got) is type(r.eq) and got == r.eq)


def typed_route(step: Step) -> Callable:
    """The event, or the label of the first `when` route whose condition holds. No annotation: the router reads the
    graph's full state, including what the emitting node just wrote."""
    allowed = set(step.on) | ({HANDOFF} if isinstance(step, CallStep) else set())

    def choose(state):
        event = state["event"]
        if event not in allowed:
            raise Refused("event_not_in_step")
        return next((_label(event, r) for r in step.when.get(event, ()) if _matches(state, r)), event)
    return choose


def _path_map(step: Step) -> dict[str, str]:
    out = {e: f"{t}__enter" for e, t in step.on.items()}
    out |= {_label(e, r): f"{r.to}__enter" for e, rs in step.when.items() for r in rs}
    return out | ({HANDOFF: END} if isinstance(step, CallStep) else {})


REVIEW_EVENTS = Literal["approved", "edited", "rejected", "timeout"]  # a review step resumes on one of these, from call-state only


def is_waiting(step: Step) -> bool:
    return step.type in ("agent", "collect", "confirm", "review") or (step.type == "say" and step.required)


def route(on: dict[str, str]) -> Callable[[FlowState], str]:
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
        return on[route(on)({"step": step, "event": event, "seq": 0})]
    except Refused:
        return None


async def _no_effects(step_id: str, state: dict) -> str | None:
    return None


def hosted_waiting(step: Step) -> bool:
    """Inside call-state every step with edges waits: its event comes later, from the worker or a call-state route (an
    action's outcome, a say step's `ok`). A call step does not: its effect decides the handoff at once."""
    return bool(step.on) and step.type != "call"


def compile_flow(doc: FlowDoc, effects: EnterFn | None = None, *, sync: bool = False, hosted: bool = False) -> StateGraph:
    """`effects=None` compiles the same shape with stubs that do nothing, to check a flow compiles. `sync=True` takes a
    sync EnterFn and makes sync nodes, for the sync API (call-state runs the graph inside its lock); same shape.
    `hosted=True` is call-state's shape: one resume is one transition (hosted_waiting)."""
    enter = effects or _no_effects
    typed = graph_only(doc)  # a v1 document keeps exactly the untyped shape, so its structure digest is unchanged
    graph = StateGraph(state_schema(doc) if typed else FlowState)
    guard = (lambda fn: checked_writes(doc, fn)) if typed else (lambda fn: fn)
    graph.add_edge(START, f"{doc.start}__enter")
    for sid, step in doc.steps.items():
        waiting = hosted_waiting(step) if hosted else is_waiting(step)

        def entered(state: FlowState, event: str | None, sid: str = sid, waiting: bool = waiting, step: Step = step) -> dict:
            event = None if waiting else event
            return {"step": sid, "event": event, "seq": state["seq"] + 1, **_delta(step, event)}

        if sync:
            def enter_node(state: FlowState, sid: str = sid, entered: Callable = entered) -> dict:
                return entered(state, enter(sid, dict(state)))
        else:
            async def enter_node(state: FlowState, sid: str = sid, entered: Callable = entered) -> dict:
                return entered(state, await enter(sid, dict(state)))

        graph.add_node(f"{sid}__enter", guard(enter_node))
        source = f"{sid}__enter"
        if waiting:
            if step.type == "review":
                # a person's decision: the resume value is checked against the closed list (a bad one raises and saves
                # nothing, so the engine holds the call); the payload is ids only, never the action's arguments
                def wait_node(state: FlowState, sid: str = sid, step: Step = step) -> dict:
                    event = interrupt({"step": sid, "review": True}, response_schema=REVIEW_EVENTS)
                    return {"event": event, **_delta(step, event)}
            else:
                def wait_node(state: FlowState, sid: str = sid, step: Step = step) -> dict:
                    event = interrupt({"step": sid})
                    return {"event": event, **_delta(step, event)}

            graph.add_node(f"{sid}__wait", guard(wait_node))
            graph.add_edge(source, f"{sid}__wait")
            source = f"{sid}__wait"
        if typed and step.on:
            graph.add_conditional_edges(source, typed_route(step), _path_map(step))
        elif step.on:
            graph.add_conditional_edges(source, route(step.on), {e: f"{t}__enter" for e, t in step.on.items()})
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


def mermaid(graph: StateGraph) -> str:
    """Mermaid text for a compiled-from-flow StateGraph: plain edges, then one arrow per (source, target) with its events
    (LangGraph's own drawing keeps at most one label per pair of nodes)."""
    ids = {START: "begin", END: "finish"}  # `end` is a Mermaid keyword
    labels: dict[tuple[str, str], list[str]] = {}
    for source, branches in graph.branches.items():
        for branch in branches.values():
            for event, target in branch.ends.items():
                labels.setdefault((source, target), []).append(event)
    lines = ["graph TD"]
    lines += [f"  {ids.get(s, s)} --> {ids.get(t, t)}" for s, t in sorted(graph.edges)]
    lines += [f'  {ids.get(s, s)} -. "{", ".join(events)}" .-> {ids.get(t, t)}' for (s, t), events in labels.items()]
    return "\n".join(lines)


@dataclass(frozen=True)
class CompileResult:
    errors: list[Issue]
    picture: str  # Mermaid text; empty when the graph could not be built


def compile_check(doc: FlowDoc) -> CompileResult:
    """Builds and compiles the document's graph with stub effects, in both shapes that run (the worker's, and call-state's
    sync hosted one), and draws call-state's. Never runs a node."""
    try:
        compile_flow(doc).compile()
        graph = compile_flow(doc, sync=True, hosted=True)
        graph.compile()
    except Exception as e:  # any build fault means the graph engine could not run this document
        return CompileResult([Issue("compile_failed", None, f"the graph could not be built: {str(e)[:200]}")], "")
    return CompileResult([], mermaid(graph))
