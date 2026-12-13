"""Hosts compiled flow graphs inside call-state. One graph is compiled per (flow, sha256) and shared by every call; the
call's own effect reaches the nodes through the run context, never through the compiled graph. A move is
`Command(resume=event)` on the call's thread, with the saver bound for that move only, and it yields one plain record
per node for the `call.delta` audit row.

Call-state imports this module whatever FLOW_EXEC says, so langgraph is imported inside functions only. Every graph
function here runs under call-state's lock, inside `mutate`: the lock is the only serialisation (LangGraph has none)."""
import contextlib
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from synapse.flow import loader
from synapse.flow.gate import GRAPH_ENGINE_OFF
from synapse.flow.model import ActionStep, AgentStep, FlowDoc, graph_only

log = logging.getLogger("synapse.callstate")

needs_graph = graph_only  # a document using state, set, when or call: only the graph can run it


class HostRefused(ValueError):
    """A plain refusal with a stable reason: graph_engine_off, doc_mismatch, compile_failed, no_thread, thread_exists,
    thread_finished, thread_broken, event_refused. A refusal before the run touches no saver."""

    def __init__(self, reason: str, message: str):
        super().__init__(f"{reason}: {message}")
        self.reason, self.message = reason, message


def engine_for(doc: FlowDoc, flow_exec: str | None) -> str:
    """"graph" when FLOW_EXEC is graph, else "machine"; a graph-only document is refused rather than run on the machine
    with its state ignored."""
    if flow_exec == "graph":
        return "graph"
    if needs_graph(doc):
        raise HostRefused("graph_engine_off", GRAPH_ENGINE_OFF)
    return "machine"


@dataclass(frozen=True)
class RunCtx:
    """What one move of one call needs, passed as the run context: `effect(step_id, state)` does the step's effect and
    returns the event of a step that does not wait, else None."""
    call_id: str
    effect: Callable[[str, dict], str | None]
    doc: FlowDoc  # the pinned document: checks the event before the run, names the agent and tool on each record


def _effect(step_id: str, state: dict) -> str | None:
    """The one effect every cached graph is compiled with: it finds the call's effect in the run context."""
    from langgraph.runtime import get_runtime
    return get_runtime().context.effect(step_id, state)


def _compile(doc: FlowDoc, sha256: str, hosted: bool = False):
    if loader.sha256(doc) != sha256:
        raise HostRefused("doc_mismatch", f"{doc.flow}: the document does not hash to {sha256[:12]}")
    from synapse.workers import flow_graph
    try:
        return flow_graph.compile_flow(doc, _effect, sync=True, hosted=hosted).compile()  # no saver: one is bound per move
    except Exception as e:  # any build fault: this document cannot run on the graph
        raise HostRefused("compile_failed", f"{doc.flow}: the graph could not be built: {str(e)[:200]}") from e


def _same_doc(doc: FlowDoc, held: FlowDoc, sha256: str) -> None:
    """A hit is by key alone, so a caller that pairs a document with another version's sha would run that version's graph.
    The same object passes at once; any other copy must hash to the key."""
    if doc is not held and loader.sha256(doc) != sha256:
        raise HostRefused("doc_mismatch", f"{doc.flow}: the document does not hash to {sha256[:12]}")


class _Pending:
    def __init__(self, doc: FlowDoc):
        self.doc = doc
        self.done = threading.Event()
        self.graph = None
        self.error = HostRefused("compile_failed", "the compile did not finish")


class GraphCache:
    """Compiled graphs by (flow, sha256), least recently used evicted past `max_size`. One compile per key however many
    threads ask; other keys never wait on it. A failed compile leaves no entry. `hosted`: call-state's shape, where every
    step with edges waits (flow_graph.hosted_waiting)."""

    def __init__(self, max_size: int = 64, hosted: bool = False):
        self._max, self._lock, self._hosted = max_size, threading.Lock(), hosted
        self._graphs: OrderedDict[tuple[str, str], tuple[FlowDoc, Any]] = OrderedDict()  # key -> (the document it compiled, graph)
        self._pending: dict[tuple[str, str], _Pending] = {}
        self.stats = {"hits": 0, "misses": 0, "evictions": 0}  # a waiter on another thread's compile counts as a hit

    def __len__(self) -> int:
        return len(self._graphs)

    def get(self, doc: FlowDoc, sha256: str):
        key = (doc.flow, sha256)
        with self._lock:
            if (held := self._graphs.get(key)) is not None:
                self._graphs.move_to_end(key)
                _same_doc(doc, held[0], sha256)
                self.stats["hits"] += 1
                return held[1]
            pending, owner = self._pending.get(key), False
            if pending is None:
                pending, owner = _Pending(doc), True
                self._pending[key] = pending
                self.stats["misses"] += 1
            else:
                self.stats["hits"] += 1
        if not owner:
            pending.done.wait()
            if pending.graph is None:
                raise HostRefused(pending.error.reason, pending.error.message)
            _same_doc(doc, pending.doc, sha256)
            return pending.graph
        try:
            started = time.perf_counter()
            pending.graph = _compile(doc, sha256, self._hosted)
            log.info("flow graph compiled: %s %s in %.1f ms", doc.flow, sha256[:12], (time.perf_counter() - started) * 1000)
        except HostRefused as e:
            pending.error = e
            raise
        finally:
            with self._lock:
                del self._pending[key]
                if pending.graph is not None:
                    self._graphs[key] = (doc, pending.graph)
                    while len(self._graphs) > self._max:
                        (flow, old), _ = self._graphs.popitem(last=False)
                        self.stats["evictions"] += 1
                        log.info("flow graph evicted: %s %s", flow, old[:12])
            pending.done.set()
        return pending.graph

    def warm_all(self, docs: Iterable[tuple[FlowDoc, str]]) -> list[HostRefused]:
        """Compiles each published (document, sha256) at boot; the refusals come back, so one bad flow stops no other."""
        failed = []
        for doc, sha256 in docs:
            try:
                self.get(doc, sha256)
            except HostRefused as e:
                failed.append(e)
        return failed


def served_flows(flows, studio) -> list[tuple[FlowDoc, str]]:
    """(document, sha256) of every flow a new call can start on: flows/'s active versions and the studio's lines."""
    published = [(doc, sha) for _, sha, doc in (flows.snapshot.active.values() if flows.snapshot else ())]
    return [*published, *getattr(studio, "docs", list)()]


class SaverBinder(Protocol):
    """Binds this move's checkpoint saver to the shared compiled graph and returns the bound copy. A stock saver keeps
    one head per (thread, checkpoint_ns), so a subgraph's checkpoints never overwrite the parent's."""

    def bind(self, graph): ...


class MemoryBinder:
    """Tests only: one InMemorySaver for every move. It keeps every checkpoint of every thread."""

    def __init__(self):
        from langgraph.checkpoint.memory import InMemorySaver
        self.saver = InMemorySaver()

    def bind(self, graph):
        return graph.copy(update={"checkpointer": self.saver})


@dataclass(frozen=True)
class NodeRecord:
    """One node run, as plain data for the `call.delta` audit row. `delta` holds the node's writes (state values only:
    ids, bools, ints). agent and tool come from the document; cost is not known to the graph."""
    call_id: str
    node: str
    step: str | None
    ns: str  # "" for the flow graph itself, "<node>:<task id>" inside a subgraph
    lg_step: int
    delta: dict
    status: str  # done, waiting (an interrupt: not a failure) or failed
    started: str  # ISO times from LangGraph's debug stream
    ended: str
    duration_ms: float
    agent: str | None = None
    tool: str | None = None
    cost: float | None = None

    def span_attributes(self) -> dict:
        """The span attributes of this node: ids and numbers, never the delta (see tracing.SPAN_KEYS)."""
        out = {"synapse.flow.node": self.node, "synapse.flow.node_status": self.status,
               "synapse.flow.node_ms": self.duration_ms, "synapse.flow.lg_step": self.lg_step}
        return out | ({"synapse.flow.agent": self.agent} if self.agent else {}) | (
            {"synapse.tool.name": self.tool} if self.tool else {})


@dataclass(frozen=True)
class Move:
    records: tuple[NodeRecord, ...]
    next: tuple[str, ...]  # empty once the graph has reached its end
    values: dict

    @property
    def waiting(self) -> bool:
        return bool(self.next)


def _config(thread: str) -> dict:
    return {"configurable": {"thread_id": thread}}


def _step_of(node: str) -> str | None:
    step, sep, kind = node.rpartition("__")
    return step if sep and kind in ("enter", "wait") else None


def _record(ctx: RunCtx, ns: tuple[str, ...], payload: dict, started: tuple[str, int], ended: str) -> NodeRecord:
    step = _step_of(payload["name"])
    spec = ctx.doc.steps.get(step) if step else None
    ms = (datetime.fromisoformat(ended) - datetime.fromisoformat(started[0])).total_seconds() * 1000
    status = "failed" if payload["error"] is not None else "waiting" if payload["interrupts"] else "done"
    return NodeRecord(ctx.call_id, payload["name"], step, "|".join(ns), started[1], dict(payload["result"]), status,
                      started[0], ended, round(ms, 3), spec.agent if isinstance(spec, AgentStep) else None,
                      spec.action if isinstance(spec, ActionStep) else None)


def _run(bound, thread: str, inp: Any, ctx: RunCtx, durability: str | None) -> Move:
    """Consumes the whole stream before returning, so the saver's background writes have landed. A raise leaves no
    records: the caller rolls the move back."""
    cfg, opened, records = _config(thread), {}, []
    stream = bound.stream(inp, cfg, context=ctx, stream_mode=["debug"], subgraphs=True, durability=durability)
    with contextlib.closing(stream):
        for ns, _mode, chunk in stream:
            payload = chunk["payload"]
            if chunk["type"] == "task":
                opened[payload["id"]] = (chunk["timestamp"], chunk["step"])
            elif chunk["type"] == "task_result":
                started = opened.pop(payload["id"], (chunk["timestamp"], chunk["step"]))
                records.append(_record(ctx, ns, payload, started, chunk["timestamp"]))
    after = bound.get_state(cfg)
    return Move(tuple(records), tuple(after.next), dict(after.values))


def start(graph, binder: SaverBinder, thread: str, initial: dict, ctx: RunCtx, *, durability: str | None = None) -> Move:
    """Runs a new thread from START to its first wait. A thread that already has a checkpoint is refused: a new run on
    it would carry the old state into the new flow."""
    bound = binder.bind(graph)
    if bound.get_state(_config(thread)).created_at is not None:
        raise HostRefused("thread_exists", f"thread {thread} has already started")
    return _run(bound, thread, initial, ctx, durability)


def dispatch(graph, binder: SaverBinder, thread: str, event: str, ctx: RunCtx, *, durability: str | None = None) -> Move:
    """Resumes the call's thread with `event`, after the route has fenced and checked it.

    The event is checked against the waiting step here, before the run: a run the graph's router refuses leaves the bad
    resume value and an error as pending writes, and the next resume would reuse them. Any raise from the run leaves
    such writes too, so the caller must roll the move back (never commit it as a deliberate refusal). A thread that
    still holds a failed task is refused as broken, because a resume would re-run that task and drop the event."""
    from langgraph.types import Command
    bound = binder.bind(graph)
    state = bound.get_state(_config(thread))
    if state.created_at is None:
        raise HostRefused("no_thread", f"thread {thread} has not started")
    if any(t.error is not None for t in state.tasks):
        raise HostRefused("thread_broken", f"thread {thread} holds a failed step; it must be rebuilt")
    if not state.next:
        raise HostRefused("thread_finished", f"thread {thread} has reached the end of its flow")
    for node in state.next:
        step = _step_of(node)
        if node.endswith("__wait") and step in ctx.doc.steps and event not in ctx.doc.steps[step].on:
            raise HostRefused("event_refused", f"step {step} has no event {event}")
    return _run(bound, thread, Command(resume=event), ctx, durability)


def resync(graph, binder: SaverBinder, thread: str, values: dict, *, as_node: str | None = None) -> None:
    """Writes stored values onto the thread. `update_state` sends values through the reducers, so a reducer channel
    gets Overwrite (5 onto 1 stays 5); a plain channel gets the value, as Overwrite would be stored there as is.
    `as_node` rebuilds an empty thread at a position: `<step>__enter` leaves it waiting at that step."""
    from langgraph.channels.binop import BinaryOperatorAggregate
    from langgraph.types import Overwrite
    bound = binder.bind(graph)
    wrapped = {k: Overwrite(v) if isinstance(bound.channels.get(k), BinaryOperatorAggregate) else v
               for k, v in values.items()}
    bound.update_state(_config(thread), wrapped, as_node=as_node)
