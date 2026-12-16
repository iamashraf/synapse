"""The LangGraph flow engine. Call-state decides every move; the graph is a sequencer and a checker. For each move the
engine replays the move's event through the graph (the compiled flow in flow_graph.py) and compares the graph's target
step with call-state's. A disagreement holds the call and adopts call-state's position; the graph never moves it back.
One task owned by the engine runs the graph, so a cancelled LiveKit task never stops a node half way."""
import asyncio
import logging
from collections import deque
from dataclasses import dataclass, field, replace

from langgraph.graph import START
from langgraph.types import Command
from pydantic import TypeAdapter, ValidationError

from synapse.errlog import task_failed
from synapse.flow.graphview import from_graph_view
from synapse.flow.loader import FlowFormatError
from synapse.flow.machine import Refused
from synapse.tracing import call_attributes
from synapse.workers import flow_direct
from synapse.workers.common import audit_rows
from synapse.workers.flow_direct import DirectEngine
from synapse.workers.flow_engine import FlowRefused, PositionView, StepGuardLLM
from synapse.workers.flow_graph import FlowState, build, is_waiting

log = logging.getLogger(__name__)
_STATE = TypeAdapter(FlowState)  # LangGraph does not check its state: call-state's view is checked where it enters


class GraphLLM(StepGuardLLM):
    """The LangGraph engine's model path: the step guard (the step's tools, a tool outside them refused, every chunk
    forwarded, label and model from the inner model), and only an agent, action, confirm or review step gets a model (the last three with no tools: a caller who talks while call-state runs the action is answered). Any other step raises before
    a token, so SynapseAgent.llm_node speaks MODEL_TROUBLE; an escalate step being entered never asks (its realiser speaks). It reads the engine's cached position, never the graph."""

    def _admit(self, view: PositionView | None) -> None:
        if view is None or view.type not in ("agent", "action", "confirm", "review"):  # the last three: no tools, as on the direct engine
            raise FlowRefused("not_an_agent_step")


@dataclass
class _Drive:
    """One run of the graph for a position call-state holds."""
    view: PositionView
    first: bool
    entries: list = field(default_factory=list)  # the (step, event) moves to replay
    events: deque = field(default_factory=deque)  # events still to take: the resumes, then those an action step returns
    visited: list = field(default_factory=list)
    realised: bool = False


class LangGraphEngine(DirectEngine):
    name = "langgraph"

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._doc = self._lg = self._cfg = self._driver = None
        self._jobs: asyncio.Queue | None = None
        self._gseq: int | None = None  # call-state's seq the graph stands at; behind the view while an action step runs
        self._drive: _Drive | None = None

    def llm(self, inner):
        return GraphLLM(inner, lambda: self.view)

    async def _first(self, view: PositionView) -> None:
        if view.exec == "graph":  # call-state runs this call's graph: follow its position, never replay a second graph
            log.info("call %s: call-state runs the graph; the worker follows its position", self.client.call_id)
            return await super()._first(view)
        try:
            self._doc = from_graph_view(self._graph)
        except FlowFormatError:
            raise FlowRefused("flow_unavailable") from None
        self._lg = build(self._doc, self._effect)  # InMemorySaver only
        self._cfg = {"configurable": {"thread_id": self.client.call_id}}
        self._jobs = asyncio.Queue()
        self._driver = asyncio.create_task(self._drive_loop())
        self._driver.add_done_callback(task_failed("graph driver"))
        await self._enter(view, first=True)

    async def _enter(self, view: PositionView, first: bool = False) -> None:
        """Hand the position to the driver and wait for it. A caller cancelled meanwhile leaves the run going."""
        if self._jobs is None:  # no worker graph: call-state hosts it (see _first)
            return await super()._enter(view)
        done = asyncio.get_running_loop().create_future()
        self._jobs.put_nowait((view, first, done))
        await done

    async def _drive_loop(self) -> None:
        while True:
            view, first, done = await self._jobs.get()
            try:
                await self._run(view, first)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # the type only; the call goes on
                log.warning("call %s: graph run failed: %s", self.client.call_id, type(e).__name__)
                self._gseq = None  # the thread may sit at a failed node: the next view resyncs
                if first and not done.done():
                    done.set_exception(e)  # start() raises: the worker falls back to the legacy path
                try:  # a fault in the fault path must not end the driver: every later step would wait on it for ever
                    self._fault("failed", "graph_failed", **{"error.type": type(e).__name__})
                    if not first:
                        await self.hold("graph_mismatch")  # audible: the trouble line, then the closing on a second; the closed code list has no "graph_error"
                except Exception as fault:
                    log.error("call %s: graph fault handling failed: %s", self.client.call_id, type(fault).__name__)
            finally:
                if not done.done():
                    done.set_result(None)

    # --- traceability: one flow.graph span per graph move, and a worker audit row per fault

    def _graph_span(self, move: str, step: str | None = None, **more) -> None:
        v = self.view
        attrs = {**call_attributes(self.client.call_id, (v.agent if v else None) or ""), "synapse.flow.graph": move,
                 "synapse.flow.engine": self.name, **({"synapse.flow.step": step} if step else {}), **more}
        with flow_direct.tracer.start_as_current_span("flow.graph", attributes=attrs):
            pass

    def _paused(self, out) -> None:
        """The graph stopped at a step's interrupt: it waits there for call-state's next move."""
        if waits := (out or {}).get("__interrupt__"):
            self._graph_span("pause", (getattr(waits[0], "value", None) or {}).get("step"))

    def _fault(self, move: str, reason: str, **more) -> None:
        """A failed run or a disagreement with call-state: the span, and a row in the worker's trail for Explain."""
        self._graph_span(move, self.view.step if self.view else None, **more)
        audit_rows(self.client.call_id, (self.view.agent if self.view else None) or "", [("flow.graph", "error", reason)])

    # --- one run

    def _stalled(self, step_id: str) -> bool:
        """A step call-state runs by itself (an action): the graph is not driven into it until the run is settled."""
        step = self._doc.steps[step_id]
        return not is_waiting(step) and bool(step.on)

    def _check(self, view: PositionView) -> None:
        """The view's state is the FlowState every graph state here is built from: typed, at a step of the pinned doc."""
        try:
            _STATE.validate_python({"step": view.step, "event": None, "seq": view.seq}, strict=True)
        except ValidationError:
            raise FlowRefused("bad_state") from None
        if view.step not in self._doc.steps:
            raise FlowRefused("bad_state")

    async def _run(self, view: PositionView, first: bool) -> None:
        self._check(view)
        self._drive = job = _Drive(view, first)
        if self._gseq is None:
            await self._resync(job)
        else:
            gap = view.seq - self._gseq
            if gap <= 0:
                return  # a position the graph already holds: a repeat
            if gap > len(view.path) or view.path[-1][0] != view.step:
                # seq jumped past what the path holds, or the position changed without a move (a call-state restart
                # put it back to a confirm step): not a mismatch
                await self._resync(job)
            else:
                job.entries = list(view.path[-gap:])
                held = self._stalled(view.step)  # its move stays pending until the run settles
                if held:
                    job.entries.pop()
                if await self._replay(job):
                    self._gseq = view.seq - held
                else:
                    await self._mismatch(job)
                    return
        if not job.realised:
            await self.realiser.enter(view, self.session, first=first)

    async def _replay(self, job: _Drive) -> bool:
        """Drive the graph through the entries; True when its steps are the ones call-state's path names."""
        if not all(isinstance(e, str) for _, e in job.entries):  # resumes and an action step's events alike
            raise FlowRefused("bad_state")
        job.events = deque(e for _, e in job.entries)
        try:
            while job.events:
                event = job.events.popleft()
                self._graph_span("resume", **{"synapse.flow.event": event})
                out = await self._lg.ainvoke(Command(resume=event), self._cfg)
                self._paused(out)
                if "__interrupt__" not in out and job.events:
                    return False
        except Refused:  # the graph's router has no such edge
            return False
        return job.visited == [s for s, _ in job.entries]

    async def _mismatch(self, job: _Drive) -> None:
        """The graph and call-state disagree: hold, adopt call-state's step, never move call-state."""
        self._fault("mismatch", "graph_mismatch")
        job.visited.clear()
        await self._resync(job)
        await self.hold("graph_mismatch")
        if not self.handing_over and not job.realised:  # a hand-over to a person realises nothing
            await self.realiser.enter(job.view, self.session, first=job.first)

    async def _effect(self, step_id: str, state: dict) -> str | None:
        """The graph's enter node. Only the step the run ends on is realised; an action step's event is the next one taken."""
        job = self._drive
        job.visited.append(step_id)
        if len(job.visited) <= len(job.entries):
            self._trace("graph", job.entries[len(job.visited) - 1][1], replace(job.view, step=step_id))
        if step_id == job.view.step and len(job.visited) == max(len(job.entries), 1) and not job.realised:
            job.realised = True
            await self.realiser.enter(job.view, self.session, first=job.first)
        step = self._doc.steps[step_id]
        return job.events.popleft() if not is_waiting(step) and step.on and job.events else None

    # --- entering the graph at a step

    def _before(self, step_id: str) -> tuple[str, str] | None:
        """(a step with an edge into `step_id`, the event of that edge); a confirm step first."""
        into = [(s, e) for s, st in self._doc.steps.items() for e, t in st.on.items() if t == step_id]
        return next(((s, e) for s, e in into if self._doc.steps[s].type == "confirm"), into[0] if into else None)

    async def _resync(self, job: _Drive) -> None:
        """Start the thread at call-state's step (no recompile): update the state as if a node just ran, so the next
        node is the one wanted. Waiting step with effects_done: its `__wait` node. Else its `__enter` node, through
        the step before it. An action step is not entered: the graph waits on the step before it."""
        view, step, seq = job.view, job.view.step, job.view.seq
        job.entries, job.events = [], deque()
        stalled, seen = self._stalled(step), {step}
        while stalled and (before := self._before(step)):
            step, seq = before[0], seq - 1
            if step in seen:  # a say/action cycle of a pinned doc: never spin the worker's loop
                raise FlowRefused("flow_cycle")
            seen.add(step)
            stalled = self._stalled(step)
        wait = is_waiting(self._doc.steps[step]) and (view.effects_done or step != view.step)
        if wait:
            values, as_node = {"step": step, "event": None, "seq": seq}, f"{step}__enter"
        elif step == self._doc.start:
            values, as_node = {"step": step, "event": None, "seq": seq}, START
        else:
            if (before := self._before(step)) is None:  # no edge leads here: the pinned doc cannot reach this step
                raise FlowRefused("bad_state")
            prev, event = before
            values, as_node = {"step": prev, "event": event, "seq": seq - 1}, f"{prev}__{'wait' if is_waiting(self._doc.steps[prev]) else 'enter'}"
        await self._lg.aupdate_state(self._cfg, values, as_node=as_node)
        self._graph_span("resync", step)
        self._paused(await self._lg.ainvoke(None, self._cfg))
        self._gseq = seq

    async def resume(self) -> None:
        if self._halted:
            self._gseq = None  # the graph starts again at call-state's step: a run while halted realised nothing
        await super().resume()

    async def aclose(self) -> None:
        if self._driver is not None:
            self._driver.cancel()
            await asyncio.gather(self._driver, return_exceptions=True)  # noqa: BLE001 the run stops before the engine closes; its outcome is the cancel
            while not self._jobs.empty():  # no waiter stays parked on a run that will never happen
                if not (fut := self._jobs.get_nowait()[2]).done():
                    fut.set_result(None)
        await super().aclose()
