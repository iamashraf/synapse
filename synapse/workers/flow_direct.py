"""The direct flow engine: call-state owns the position, this module writes ahead to it, keeps the deadline timer and
the ordered turn posts, and hands every new position to the realiser. No graph library."""
import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping

from livekit.agents import get_job_context
from livekit.agents.telemetry import tracer  # the worker's provider (setup_tracing); a global get_tracer has none

from synapse.callstate.flowstate import worker_deliverable
from synapse.flow.model import AgentStep
from synapse.tracing import call_attributes
from synapse.workers import lines
from synapse.workers.closing import note_end, person_has_call
from synapse.workers.flow_engine import FlowRefused, PositionView, StepGuardLLM
from synapse.workers.flow_steps import LINES, StepRealiser
from synapse.workers.human import start_fault_handoff

log = logging.getLogger(__name__)
sleep = asyncio.sleep  # a name of this module, so a test can run the timer on a fake clock
RETRY_FLOOR = 0.5  # seconds before a timer that call-state answered "not due" tries again
SPOKEN_WAIT = 1.0  # seconds deliver() waits at most for the report of a reply that started and is not yet reported
LAPSE_EVENTS = ("timeout", "max_turns")  # an `end` step reached by one of these, with no line of its own, says LAPSE or TURN_LIMIT first
HOLD_REASONS = ("graph_mismatch", "agent_mismatch", "event_refused", "transition_limit", "hold_limit")  # the closed list
HOLD_POST_WAIT = 1.0  # seconds a report of the closing hold is waited for, and the longest any report may run
NO_PROGRESS_LIMIT = 3  # firings in a row that moved nothing: the timer stops (call-state's own clock still applies)


def _graph_ok(g) -> bool:
    """The shape the engine reads: lists of nodes (id, type) and edges (from, event, to)."""
    try:
        return (all(isinstance(n["id"], str) and isinstance(n["type"], str) for n in g["nodes"])
                and all(isinstance(e["from"], str) and isinstance(e["event"], str) and isinstance(e["to"], str)
                        for e in g["edges"]))
    except (KeyError, TypeError):
        return False


def _last_move(path) -> str | None:
    """The event of the last path entry that is a move (a `spoken` entry is a count)."""
    return next((e.get("event") for e in reversed(path or []) if e.get("event") != "spoken"), None)


class DirectEngine:
    name = "direct"  # the engine label on the call's spans and its worker audit row

    def __init__(self, client, session=None, realiser: StepRealiser | None = None):
        self.client, self.session = client, session  # the session is bound after it is built (its model needs us)
        self._outstanding: asyncio.Event | None = None  # set when an assistant reply that started has been reported
        self.realiser = realiser or StepRealiser(client)
        self.realiser.engine = self
        self.view: PositionView | None = None
        self.holds = 0
        self._graph: Mapping | None = None
        self._timer: asyncio.Task | None = None
        self._queue: asyncio.Queue[Callable[[], Awaitable]] | None = None
        self._worker: asyncio.Task | None = None
        self._stopped = False
        self._halted = False  # stopped by a fault handoff (halt), the one stop a hand-back undoes (resume)
        self._idle = 0
        self._reports: set[asyncio.Task] = set()

    def agent_state(self, ev) -> None:
        """The session's `agent_state_changed`: a reply that starts speaking is outstanding until its item is reported."""
        if ev.new_state == "speaking" and self._outstanding is None:
            self._outstanding = asyncio.Event()

    @property
    def first_agent(self):
        return self.realiser.first_agent

    def agent_step(self, step_id: str | None = None) -> AgentStep | None:
        """The agent step `step_id` (default: the current one) from the pinned graph, for the agent that serves it."""
        node = next((n for n in (self._graph or {}).get("nodes", ()) if n["id"] == (step_id or self.view.step)), None)
        if node is None or node.get("type") != "agent":
            return None
        edges = [e for e in self._graph["edges"] if e["from"] == node["id"]]
        return AgentStep(**{k: v for k, v in node.items() if k != "id"}, on={e["event"]: e["to"] for e in edges},
                         lines={e["event"]: e["line"] for e in edges if "line" in e})

    def llm(self, inner):
        return StepGuardLLM(inner, lambda: self.view)

    def _view(self, d) -> PositionView:
        return d if isinstance(d, PositionView) else PositionView.from_view(d, self._graph)

    async def start(self) -> PositionView:
        graph = await self.client.get_flow_graph()
        pinned = graph.get("graph") if isinstance(graph, Mapping) else None
        if "refused" in graph or not _graph_ok(pinned):  # refused or malformed: no body, so no tools; the worker goes legacy
            raise FlowRefused("flow_unavailable")
        self._graph = pinned
        d = await self.client.get_flow()
        if "refused" in d:
            raise FlowRefused("flow_unavailable")
        self.view = self._view(d)
        self._arm(self.view)
        self._trace("start", "start")
        await self._first(self.view)
        return self.view

    async def _first(self, view: PositionView) -> None:
        await self.realiser.enter(view, self.session, first=True)

    async def _enter(self, view: PositionView) -> None:
        """Realise the position call-state holds."""
        await self.realiser.enter(view, self.session)

    async def session_started(self) -> None:
        """The session has started: a first step that is not an agent step is realised now, not before."""
        await self.realiser.started(self.session)

    # --- the position

    async def deliver(self, event: str, detail: Mapping[str, str] | None = None, *, speak: bool = True, said: bool = False,
                      away: bool = False, at: PositionView | None = None) -> PositionView:
        """A worker event: written ahead to call-state, then realised. 409: the position moved or the event was not
        due, so it is read again and nothing is said. 403: this worker is stale (a redispatch took the call). `away`: the
        caller stayed silent after STILL_THERE, so call-state takes a timeout into an end step before its deadline."""
        if self._stopped:
            return self.view
        if not worker_deliverable(event):  # handoff_*, confirm_* and yes are call-state's own: refused here, as it would be there
            log.warning("call %s: event %s refused: not a worker event (event_refused)", self.client.call_id, event)
            self._report("event_refused")
            return self.view
        await self._after_report()
        if self._stopped:  # a fault handed the call to a person while the report was awaited
            return self.view
        if at is not None and (at.step, at.seq) != (self.view.step, self.view.seq):
            return self.view  # `at`, the step whose event this is, was left meanwhile: never posted from the new one
        before = self.view
        try:
            r = await self.client.flow_event(event, before.step, before.seq, **({"away": True} if away else {}))
        except Exception as e:
            raise FlowRefused(f"call_state_{type(e).__name__}") from None
        match r.get("status"):
            case 403 if r.get("refused") == "not a worker event":  # this event is refused: the worker is not stale
                log.warning("call %s: event %s refused by call-state: not a worker event (event_refused)", self.client.call_id, event)
                self._report("event_refused")
                return self.view
            case 403:
                await self._stop()
                return self.view
            case 409 if r.get("refused") == "too_many_transitions":
                await self.hold("transition_limit")
                return self.view
            case 409:
                await self._reread()
                return self.view
        if "refused" in r:
            raise FlowRefused("refused")
        new = self._view(r)
        if new.seq <= self.view.seq:
            return self.view  # this position (a repeat's answer) or a newer one was taken while the post was in flight
        self._trace("deliver", event, new)
        if speak and not self._stopped and (line := LINES.get(dict(before.lines).get(event, ""))):
            self.session.say(line)
            said = True
        await self._take(new, event, said)
        return self.view

    async def _after_report(self) -> None:
        """A reply is being spoken and not yet reported: its report goes to call-state first, so it is counted on the
        step it was said on. At most SPOKEN_WAIT; a reply that never reports (cut before any text) does not hold the call."""
        pending = self._outstanding
        if pending is None:
            return
        try:
            await asyncio.wait_for(pending.wait(), SPOKEN_WAIT)
        except TimeoutError:
            if self._outstanding is pending:
                self._outstanding = None

    async def observed(self, view) -> None:
        """Call-state moved the position itself (a handoff joined, a confirmation asked, a yes, a freeze result), or
        a response shows that it did: never moved back, and nothing happens for a position already held."""
        if self._stopped:
            return
        new = self._view(view)
        old = self.view
        if new.seq < old.seq or (new.step, new.seq) == (old.step, old.seq):
            if new.seq == old.seq:
                self.view = new
            return
        self._trace("observed", "observed", new)
        await self._take(new, _last_move(view.get("path") if isinstance(view, Mapping) else None))

    async def _take(self, new: PositionView, event: str | None = None, said: bool = False) -> None:
        if self._stopped:  # an answer that landed after halt(): adopted, never realised (a person has the call)
            self.view = new
            return
        self.view, self._idle = new, 0
        self._arm(new)
        if new.type == "end" and event in LAPSE_EVENTS:
            deps = self.session.userdata
            note_end(deps, "turn_limit" if event == "max_turns" else "lapse")  # why the end step closes the call
            if not new.line and not said and not person_has_call(deps):
                # a hang-up is never silent; the end step then drains and closes
                self.session.say(lines.TURN_LIMIT if event == "max_turns" else lines.LAPSE, allow_interruptions=False)
        await self._enter(new)

    async def _reread(self) -> None:
        d = await self.client.get_flow()
        if "refused" in d:
            return
        new, old = self._view(d), self.view
        if (new.step, new.seq) != (old.step, old.seq) and new.seq >= old.seq:
            self._trace("reread", "moved", new)
            await self._take(new, _last_move(d.get("path")))
        else:
            self.view = new
            self._idle += 1
            if self._idle < NO_PROGRESS_LIMIT:
                self._arm(new, floor=RETRY_FLOOR)

    def halt(self) -> None:
        """A fault handed the call to a person (human.start_fault_handoff): the assistant acts on the flow no more. Call-state
        keeps the position; no event, turn or timer is sent from here on."""
        self._stopped = self._halted = True
        self._cancel_timer()

    async def resume(self) -> None:
        """A person handed the faulted call back (agent.py): the flow goes on from call-state's position as read now (the
        person may have moved it), with the timer and the step guard on it. Only after halt(): a stale or closing engine
        stays stopped. The hold count is kept, so a flow that faults again goes to a person at once. A failed read is a
        fault: the call goes to a person again."""
        if not self._halted:
            return
        self._halted = self._stopped = False
        try:
            d = await self.client.get_flow()
            if "refused" in d:
                raise FlowRefused("refused")
        except Exception as e:  # the type only
            log.warning("call %s: flow not resumed after a hand-back: %s", self.client.call_id, type(e).__name__)
            start_fault_handoff(self.session.userdata, self.session)
            return
        new = self._view(d)
        self._trace("resume", "resume", new)
        await self._take(new)

    async def _stop(self) -> None:
        log.warning("call %s: flow engine stopped: this worker is stale", self.client.call_id)
        self._stopped, self._halted = True, False
        self._cancel_timer()

    async def confirm_over(self, event: str) -> None:
        """A confirmation ended without a yes (no, unclear, failed): tell call-state, but only when it still waits on
        that confirmation. After a yes nothing is posted; call-state moved the position itself."""
        if self._stopped:
            return
        try:
            d = await self.client.get_flow()
            if "refused" in d:
                return
            await self.observed(d)
            if self.view.type == "confirm":
                await self.deliver(event, speak=False)  # the existing code says the line
        except Exception as e:
            log.warning("call %s: confirmation outcome not posted: %s", self.client.call_id, type(e).__name__)

    def entered_after(self, text: str) -> Callable[[], None]:
        """Post /flow/entered for the current step once the session has finished saying `text` (the read-back).
        Returns the call that posts, for the same step, that the read-back has started playing."""
        step, session = self.view.step, self.session

        def item(ev):
            i = ev.item
            cut = bool(getattr(i, "interrupted", False)) and bool(i.text_content) and text.startswith(i.text_content)  # its played start
            if i.type == "message" and i.role == "assistant" and (i.text_content == text or cut):
                session.off("conversation_item_added", item)
                if not i.interrupted:
                    self.realiser.spawn(self.realiser.entered(step))
        session.on("conversation_item_added", item)
        return lambda: self.realiser.spawn(self.realiser.line_started(step))

    async def agent_entered(self, agent) -> None:
        """An agent just entered: its entry line, when due (a redispatch to a step already entered says nothing)."""
        if self.view.type == "agent" and self.view.agent == agent.label:
            await self.realiser.entry(self.view, self.session)

    # --- holding

    async def hold(self, reason: str) -> None:
        """The graph and call-state disagree: stay on this step. The first time the caller hears the trouble line;
        the second time the call goes to a person (never ended for it). The reason code is logged and reported."""
        if reason not in HOLD_REASONS:  # never a step id or free text in a log or an audit row
            raise ValueError("unknown hold reason")
        if self._stopped:  # a person has the call (or this worker is stale or closing): no trouble line after the fault line
            return
        self.holds += 1
        log.warning("call %s: flow hold %d: %s", self.client.call_id, self.holds, reason)
        self._trace("hold", reason)
        self._report(reason)
        if self.holds == 1:
            self.session.say(lines.MODEL_TROUBLE)
        else:
            log.warning("call %s: hold_limit, the call goes to a person", self.client.call_id)
            try:
                await asyncio.wait([self._report("hold_limit")], timeout=HOLD_POST_WAIT)  # before the handoff halts the engine
            finally:  # also when cancelled (a move re-armed the timer task this runs on): the call still goes to a person
                if not self._stopped:  # unless the call is closing, or this worker is stale
                    start_fault_handoff(self.session.userdata, self.session)

    def _report(self, reason: str) -> asyncio.Task:
        """Tell call-state (fire and forget, bounded): a failure or a False answer never disturbs the call."""
        async def post():
            try:
                await asyncio.wait_for(self.client.flow_hold(reason), HOLD_POST_WAIT)
            except Exception as e:  # the type only; the log line above stays the record
                log.warning("call %s: hold %s not reported: %s", self.client.call_id, reason, type(e).__name__)
        t = asyncio.create_task(post())
        self._reports.add(t)
        t.add_done_callback(self._reports.discard)
        return t

    # --- the deadline timer

    def _cancel_timer(self) -> None:
        if self._timer is not None and self._timer is not asyncio.current_task():
            self._timer.cancel()
        self._timer = None

    def _arm(self, view: PositionView, floor: float = 0.0) -> None:
        self._cancel_timer()
        if view.deadline_in is not None and not self._stopped:
            self._timer = asyncio.create_task(self._fire(max(view.deadline_in, floor)))

    async def _fire(self, delay: float) -> None:
        try:
            await sleep(delay)
            await self.deliver("timeout")
        except asyncio.CancelledError:
            raise
        except Exception as e:  # the type only
            log.warning("call %s: timeout not delivered: %s", self.client.call_id, type(e).__name__)

    # --- the ordered background posts

    def _enqueue(self, post: Callable[[], Awaitable]) -> None:
        if self._queue is None:
            self._queue = asyncio.Queue()
            self._worker = asyncio.create_task(self._drain())
        self._queue.put_nowait(post)

    async def _drain(self) -> None:
        while True:
            post = await self._queue.get()
            try:
                await post()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # logged; the call goes on
                log.warning("call %s: flow post failed: %s", self.client.call_id, type(e).__name__)

    def turn_completed(self, text: str | None = None) -> bool:
        """A caller turn ended: counted in call-state, in order, never awaited on the reply path. With the caller's
        words, a collect step that is waiting takes them (True: the model gets no reply for this turn). The words go to
        the classifier only: no call-state request carries them."""
        taken = text is not None and not self._stopped and self.realiser.listening
        if not self._stopped:
            self._enqueue(lambda: self._post_turn(text if taken else None))
        return taken

    async def _post_turn(self, heard: str | None = None) -> None:
        try:
            r = await self.client.flow_turn()
        except Exception as e:  # the type only; a taken answer still reaches its collect, which says a line when call-state is down
            log.warning("call %s: flow turn not counted: %s", self.client.call_id, type(e).__name__)
            r = {"refused": "unreachable"}
        if r.get("status") == 403:
            return await self._stop()
        if "refused" not in r:
            old, new = self.view, self._view(r)
            await self.observed(r)  # a `max_turns` move is a new position; otherwise the turn count
            if (new.step, new.seq) == (old.step, old.seq) and not self._stopped:
                self._arm(new)  # a turn restarts the step's deadline in call-state: the timer follows it
        if heard is not None and not self._stopped:  # after the count, and as its own task: the answer may wait for a line to be said
            self.realiser.spawn(self.realiser.heard(heard))

    def spoken(self, item) -> None:
        """What the caller heard of an assistant reply: a count, never text."""
        step, chars, interrupted = self.view.step, len(item.text_content or ""), bool(item.interrupted)
        reported, self._outstanding = self._outstanding, None

        async def post():
            try:
                await self.client.flow_spoken(step, interrupted, chars)
            finally:
                if reported is not None:
                    reported.set()  # a waiting deliver() goes on, also when the post failed
        if not self._stopped:
            self._enqueue(post)
        elif reported is not None:
            reported.set()

    async def aclose(self) -> None:
        self._stopped, self._halted = True, False
        self._cancel_timer()
        for t in (self._worker, *self.realiser.background, *self._reports):
            if t is not None:
                t.cancel()

    # --- traceability

    def _trace(self, how: str, event: str, view: PositionView | None = None) -> None:
        v = view or self.view
        attrs = {**call_attributes(self.client.call_id, v.agent or ""), "synapse.flow": f"{v.flow}@{v.version}",
                 "synapse.flow.step": v.step, "synapse.flow.event": event, "synapse.flow.via": how,
                 "synapse.flow.engine": self.name}
        if job := get_job_context(required=False):
            job.proc.userdata["synapse_flow"] = attrs["synapse.flow"]  # every later span of the call carries it (job_pins)
        with tracer.start_as_current_span("flow.transition", attributes=attrs):
            log.info("call %s: flow %s@%s step %s event %s via %s", self.client.call_id, v.flow, v.version, v.step, event, how)
