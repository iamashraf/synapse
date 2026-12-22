"""The direct flow engine: call-state owns the position; this module writes ahead to it, keeps the deadline timer and the
ordered turn posts, and hands every new position to the realiser."""
import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping

from livekit.agents import get_job_context
from livekit.agents.telemetry import tracer

from synapse.callstate.flowstate import worker_deliverable
from synapse.flow.model import AgentStep
from synapse.tracing import call_attributes
from synapse.workers import lines
from synapse.workers.closing import note_end, person_has_call
from synapse.workers.flow_engine import FlowRefused, PositionView, StepGuardLLM
from synapse.workers.flow_steps import LINES, StepRealiser
from synapse.workers.human import hand_to_person, start_fault_handoff

log = logging.getLogger(__name__)
sleep = asyncio.sleep
RETRY_FLOOR = 0.5
SPOKEN_WAIT = 1.0
LAPSE_EVENTS = ("timeout", "max_turns")
HOLD_REASONS = ("graph_mismatch", "agent_mismatch", "event_refused", "transition_limit", "hold_limit")
HOLD_POST_WAIT = 1.0
HOLD_CALL_LIMIT = 4  # holds in one call, over all its steps: a flow that flaps between steps still reaches a person
NO_PROGRESS_LIMIT = 3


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
    name = "direct"

    def __init__(self, client, session=None, realiser: StepRealiser | None = None):
        self.client, self.session = client, session
        self._outstanding: asyncio.Event | None = None  # set once a started assistant reply is reported
        self.realiser = realiser or StepRealiser(client)
        self.realiser.engine = self
        self.view: PositionView | None = None
        self.holds = 0  # on the current step: a move to another step zeroes it
        self.total_holds = 0
        self._graph: Mapping | None = None
        self._sha: str | None = None  # the pinned flow the graph belongs to
        self._timer: asyncio.Task | None = None
        self._queue: asyncio.Queue[Callable[[], Awaitable]] | None = None
        self._worker: asyncio.Task | None = None
        self._posting = False  # a queued post is being sent: its reply may move the call
        self._moving = 0  # deliver() or a timer's _reread() in flight: its reply may move the call
        self._stopped = False
        self._halted = False  # stopped by halt(): the one stop resume() undoes
        self._idle = 0
        self.offer_held = False  # the last deliver met an unanswered offer of a person: the caller was asked again or queued
        self._reports: set[asyncio.Task] = set()
        self._entered: set[Callable] = set()  # entered_after listeners still waiting for their line

    def agent_state(self, ev) -> None:
        """The session's `agent_state_changed`: a reply that starts speaking is outstanding until its item is reported."""
        if ev.new_state == "speaking" and self._outstanding is None:
            self._outstanding = asyncio.Event()

    @property
    def first_agent(self):
        return self.realiser.first_agent

    def agent_step(self, step_id: str | None = None) -> AgentStep | None:
        """The agent step `step_id` (default: the current one) from the pinned graph."""
        node = next((n for n in (self._graph or {}).get("nodes", ()) if n["id"] == (step_id or self.view.step)), None)
        if node is None or node.get("type") != "agent":
            return None
        edges = [e for e in self._graph["edges"] if e["from"] == node["id"]]
        return AgentStep(**{k: v for k, v in node.items() if k != "id"}, on={e["event"]: e["to"] for e in edges},
                         lines={e["event"]: e["line"] for e in edges if "line" in e})

    def llm(self, inner):
        return StepGuardLLM(inner, lambda: self.view)

    def _view(self, d) -> PositionView:
        if isinstance(d, PositionView):
            return d
        if d.get("studio_agents"):
            from synapse.workers import defined_agent
            defined_agent.register(d["studio_agents"])
        return PositionView.from_view(d, self._graph)

    async def _pinned(self, d) -> None:
        """A view of another pinned flow (call-state's graph engine handed the call on through a call step): the step
        bodies come from that flow's graph, read again. A failed read keeps the old graph; the next view tries again."""
        if not isinstance(d, Mapping) or not d.get("sha256") or d["sha256"] == self._sha:
            return
        try:
            graph = await self.client.get_flow_graph()
        except Exception as e:
            log.warning("call %s: the next flow's graph was not read: %s", self.client.call_id, type(e).__name__)
            return
        pinned = graph.get("graph") if isinstance(graph, Mapping) else None
        if "refused" not in graph and _graph_ok(pinned) and (graph.get("position") or {}).get("sha256") == d["sha256"]:
            self._graph, self._sha = pinned, d["sha256"]

    async def start(self) -> PositionView:
        graph = await self.client.get_flow_graph()
        pinned = graph.get("graph") if isinstance(graph, Mapping) else None
        if "refused" in graph or not _graph_ok(pinned):
            raise FlowRefused("flow_unavailable")
        self._graph, self._sha = pinned, (graph.get("position") or {}).get("sha256")
        d = await self.client.get_flow()
        if "refused" in d:
            raise FlowRefused("flow_unavailable")
        await self._pinned(d)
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

    async def deliver(self, event: str, detail: Mapping[str, str] | None = None, *, speak: bool = True, said: bool = False,
                      away: bool = False, at: PositionView | None = None) -> PositionView:
        self._moving += 1
        try:
            return await self._deliver(event, detail, speak=speak, said=said, away=away, at=at)
        finally:
            self._moving -= 1

    async def _deliver(self, event: str, detail: Mapping[str, str] | None, *, speak: bool, said: bool, away: bool,
                       at: PositionView | None) -> PositionView:
        """A worker event: written ahead to call-state, then realised. 409: the position moved or the event was not
        due, so it is read again and nothing is said. 403 `bad token`: this worker is stale; any other 403 is a hold. `away`: the caller stayed silent after
        STILL_THERE, so call-state takes a timeout into an end step before its deadline."""
        self.offer_held = False
        if self._stopped:
            return self.view
        if not worker_deliverable(event):
            log.warning("call %s: event %s refused: not a worker event (event_refused)", self.client.call_id, event)
            self._report("event_refused")
            return self.view
        await self._after_report()
        if self._stopped:
            return self.view
        if at is not None and (at.step, at.seq) != (self.view.step, self.view.seq):
            return self.view
        before = self.view
        try:
            r = await self.client.flow_event(event, before.step, before.seq, **({"away": True} if away else {}))
        except Exception as e:
            raise FlowRefused(f"call_state_{type(e).__name__}") from None
        match r.get("status"):
            case 403 if r.get("refused") == "not a worker event":
                log.warning("call %s: event %s refused by call-state: not a worker event (event_refused)", self.client.call_id, event)
                self._report("event_refused")
                return self.view
            case 403 if r.get("refused") == "bad token":
                await self._stop()
                return self.view
            case 403:
                await self.hold("event_refused")
                return self.view
            case 409 if r.get("refused") == "too_many_transitions":
                await self.hold("transition_limit")
                return self.view
            case 409 if r.get("refused") in ("offer_pending", "offer_lapsed"):
                await self._unanswered(r["refused"])
                return self.view
            case 409:
                await self._reread()
                return self.view
        if "refused" in r:
            raise FlowRefused("refused")
        await self._pinned(r)
        new = self._view(r)
        if new.seq <= self.view.seq:
            return self.view
        self._trace("deliver", event, new)
        if speak and not self._stopped and (line := LINES.get(dict(before.lines).get(event, ""))):
            self.session.say(line)
            said = True
        await self._take(new, event, said)
        return self.view

    async def _unanswered(self, refused: str) -> None:
        """No answer to the offer of a person (a tool result over its limit): call-state held the step's timeout. The first
        time the caller hears the offer again under a fresh window; the next, code queues a person and call-state takes the
        over_limit edge. Nobody can be queued: the fault handoff. The call is never ended here."""
        self.offer_held = True
        deps = self.session.userdata
        if refused == "offer_pending":
            deps.offer_said = True
            self.session.say(deps.lines.HUMAN_OFFER)
        elif not await hand_to_person(deps, self.session, "flow", trigger="flow_step"):
            start_fault_handoff(deps, self.session)
            return
        await self._reread()

    async def _after_report(self) -> None:
        """A reply is being spoken and not yet reported: its report goes to call-state first. At most SPOKEN_WAIT."""
        pending = self._outstanding
        if pending is None:
            return
        try:
            await asyncio.wait_for(pending.wait(), SPOKEN_WAIT)
        except TimeoutError:
            if self._outstanding is pending:
                self._outstanding = None

    async def observed(self, view) -> None:
        """Call-state moved the position itself, or a response shows that it did: never moved back; a position already
        held does nothing."""
        if self._stopped:
            return
        await self._pinned(view)
        new = self._view(view)
        old = self.view
        if new.seq < old.seq or (new.step, new.seq) == (old.step, old.seq):
            if new.seq == old.seq:
                self.view = new
            return
        self._trace("observed", "observed", new)
        await self._take(new, _last_move(view.get("path") if isinstance(view, Mapping) else None))

    async def _take(self, new: PositionView, event: str | None = None, said: bool = False) -> None:
        if self._stopped:  # adopted after halt(), never realised: a person has the call
            self.view = new
            return
        moved, held = new.step != self.view.step, self.total_holds
        self.view, self._idle = new, 0
        self._arm(new)
        if new.type == "end" and event in LAPSE_EVENTS:
            deps = self.session.userdata
            note_end(deps, "turn_limit" if event == "max_turns" else "lapse")
            if not new.line and not said and not person_has_call(deps):
                self.session.say(lines.TURN_LIMIT if event == "max_turns" else lines.LAPSE, allow_interruptions=False)
        await self._enter(new)
        if moved and self.total_holds == held:  # a step realised without a hold is progress; one that held (a mismatch) is not
            self.holds = 0

    async def _reread(self) -> None:
        self._moving += 1
        try:
            await self._read_again()
        finally:
            self._moving -= 1

    async def _read_again(self) -> None:
        d = await self.client.get_flow()
        if "refused" in d:
            return
        await self._pinned(d)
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
        """A fault handed the call to a person (human.start_fault_handoff): no event, turn or timer is sent from here on."""
        self._stopped = self._halted = True
        self._cancel_timer()

    async def resume(self) -> None:
        """A person handed the faulted call back: the flow goes on from call-state's position as read now. Only after
        halt(): a stale or closing engine stays stopped. The hold count is kept. A failed read hands the call to a person again."""
        if not self._halted:
            return
        self._halted = self._stopped = False
        try:
            d = await self.client.get_flow()
            if "refused" in d:
                raise FlowRefused("refused")
        except Exception as e:
            log.warning("call %s: flow not resumed after a hand-back: %s", self.client.call_id, type(e).__name__)
            start_fault_handoff(self.session.userdata, self.session)
            return
        await self._pinned(d)
        new = self._view(d)
        self._trace("resume", "resume", new)
        await self._take(new)

    async def _stop(self) -> None:
        log.warning("call %s: flow engine stopped: this worker is stale", self.client.call_id)
        self._stopped, self._halted = True, False
        self._cancel_timer()

    async def confirm_over(self, event: str) -> None:
        """A confirmation ended without a yes: tell call-state, but only while it still waits on that confirmation."""
        if self._stopped:
            return
        try:
            d = await self.client.get_flow()
            if "refused" in d:
                return
            await self.observed(d)
            if self.view.type == "confirm":
                await self.deliver(event, speak=False)
        except Exception as e:
            log.warning("call %s: confirmation outcome not posted: %s", self.client.call_id, type(e).__name__)

    def entered_after(self, text: str) -> Callable[[], None]:
        """Post /flow/entered for the current step once the session has finished saying `text`. Returns the call that
        posts that the read-back has started playing."""
        step, session = self.view.step, self.session

        def item(ev):
            i = ev.item
            cut = bool(getattr(i, "interrupted", False)) and bool(i.text_content) and text.startswith(i.text_content)
            if i.type == "message" and i.role == "assistant" and (i.text_content == text or cut):
                session.off("conversation_item_added", item)
                self._entered.discard(item)
                if not i.interrupted:
                    self.realiser.spawn(self.realiser.entered(step))
        session.on("conversation_item_added", item)
        self._entered.add(item)
        return lambda: self.realiser.spawn(self.realiser.line_started(step))

    async def agent_entered(self, agent) -> None:
        """An agent just entered: its entry line, when due."""
        if self.view.type == "agent" and self.view.agent == agent.label:
            await self.realiser.entry(self.view, self.session)

    @property
    def handing_over(self) -> bool:
        """The second hold on a step, or the call's HOLD_CALL_LIMIT-th, goes to a person."""
        return self.holds >= 2 or self.total_holds >= HOLD_CALL_LIMIT

    async def hold(self, reason: str) -> None:
        """The graph and call-state disagree: stay on this step. The first time on a step the caller hears the trouble line;
        the second time on it, or the HOLD_CALL_LIMIT-th in the call, the call goes to a person."""
        if reason not in HOLD_REASONS:  # never a step id or free text in a log or audit row
            raise ValueError("unknown hold reason")
        if self._stopped:
            return
        self.holds += 1
        self.total_holds += 1
        log.warning("call %s: flow hold %d: %s", self.client.call_id, self.holds, reason)
        self._trace("hold", reason)
        self._report(reason)
        if not self.handing_over:
            self.session.say(lines.MODEL_TROUBLE)
        else:
            log.warning("call %s: hold_limit, the call goes to a person", self.client.call_id)
            try:
                await asyncio.wait([self._report("hold_limit")], timeout=HOLD_POST_WAIT)
            finally:
                if not self._stopped:
                    start_fault_handoff(self.session.userdata, self.session)

    def _report(self, reason: str) -> asyncio.Task:
        """Tell call-state (fire and forget, bounded): a failure never disturbs the call."""
        async def post():
            try:
                await asyncio.wait_for(self.client.flow_hold(reason), HOLD_POST_WAIT)
            except Exception as e:
                log.warning("call %s: hold %s not reported: %s", self.client.call_id, reason, type(e).__name__)
        t = asyncio.create_task(post())
        self._reports.add(t)
        t.add_done_callback(self._reports.discard)
        return t

    def _cancel_timer(self) -> None:
        if self._timer is not None and self._timer is not asyncio.current_task():
            self._timer.cancel()
        self._timer = None

    def _arm(self, view: PositionView, floor: float = 0.0) -> None:
        self._cancel_timer()
        if view.deadline_in is not None and not self._stopped:
            self._timer = asyncio.create_task(self._fire(max(view.deadline_in, floor)))

    async def _fire(self, delay: float) -> None:
        for attempt in (1, 2):
            try:
                await sleep(delay)
                await self.deliver("timeout")
                return
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("call %s: timeout not delivered (try %d): %s", self.client.call_id, attempt, type(e).__name__)
                delay = RETRY_FLOOR
        # the deadline may be the only thing that moves this step on: a person takes the call, it is never parked
        start_fault_handoff(self.session.userdata, self.session)

    def _enqueue(self, post: Callable[[], Awaitable]) -> None:
        if self._queue is None:
            self._queue = asyncio.Queue()
            self._worker = asyncio.create_task(self._drain())
        self._queue.put_nowait(post)

    async def _drain(self) -> None:
        while True:
            post = await self._queue.get()
            self._posting = True
            try:
                await post()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("call %s: flow post failed: %s", self.client.call_id, type(e).__name__)
            finally:
                self._posting = False

    def may_take(self) -> bool:
        """The caller's next words may be a collect step's, which only the classifier hears: one waits or is about to ask,
        or a flow post, an event or a re-read is on its way, whose reply may move the call to one. observed() is not
        counted: its view was read elsewhere and is taken at once."""
        busy = self._posting or self._moving or (self._queue is not None and not self._queue.empty())
        return not self._stopped and bool(busy or self.realiser.listening or (self.view is not None and self.view.type == "collect"))

    def turn_completed(self, text: str | None = None) -> bool:
        """A caller turn ended: counted in call-state, in order, never awaited on the reply path. With the caller's
        words, a waiting collect step takes them (True: the model gets no reply for this turn). The words go to the
        classifier only; no call-state request carries them."""
        taken = text is not None and not self._stopped and self.realiser.listening
        if not self._stopped:
            self._enqueue(lambda: self._post_turn(text if taken else None))
        return taken

    async def _post_turn(self, heard: str | None = None) -> None:
        try:
            r = await self.client.flow_turn()
        except Exception as e:
            log.warning("call %s: flow turn not counted: %s", self.client.call_id, type(e).__name__)
            r = {"refused": "unreachable"}
        if r.get("status") == 403:
            if r.get("refused") == "bad token":
                return await self._stop()
            await self.hold("event_refused")
        elif "refused" not in r:
            await self._pinned(r)
            old, new = self.view, self._view(r)
            await self.observed(r)
            if (new.step, new.seq) == (old.step, old.seq) and not self._stopped:
                self._arm(new)
        if heard is not None and not self._stopped:
            self.realiser.spawn(self.realiser.heard(heard))

    def spoken(self, item) -> None:
        """What the caller heard of an assistant reply: a count, never text, and whether it held the offer of a person code
        said (an interrupted reply holds only what was played)."""
        text, deps = item.text_content or "", self.session.userdata
        step, chars, interrupted = self.view.step, len(text), bool(item.interrupted)
        offered = getattr(deps, "offer_said", False) and deps.lines.HUMAN_OFFER in text
        if offered:
            deps.offer_said = False
        reported, self._outstanding = self._outstanding, None

        async def post():
            try:
                await self.client.flow_spoken(step, interrupted, chars, offered)
            finally:
                if reported is not None:
                    reported.set()
        if not self._stopped:
            self._enqueue(post)
        elif reported is not None:
            reported.set()

    async def aclose(self) -> None:
        self._stopped, self._halted = True, False
        self._cancel_timer()
        for item in self._entered:
            self.session.off("conversation_item_added", item)
        self._entered.clear()
        tasks = [t for t in (self._worker, *self.realiser.background, *self._reports) if t is not None and t is not asyncio.current_task()]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)  # noqa: BLE001 the cancels have landed before the caller goes on; their outcomes are cancellations

    def _trace(self, how: str, event: str, view: PositionView | None = None) -> None:
        v = view or self.view
        attrs = {**call_attributes(self.client.call_id, v.agent or ""), "synapse.flow": f"{v.flow}@{v.version}",
                 "synapse.flow.step": v.step, "synapse.flow.event": event, "synapse.flow.via": how,
                 "synapse.flow.engine": self.name}
        if job := get_job_context(required=False):
            job.proc.userdata["synapse_flow"] = attrs["synapse.flow"]
        with tracer.start_as_current_span("flow.transition", attributes=attrs):
            log.info("call %s: flow %s@%s step %s event %s via %s", self.client.call_id, v.flow, v.version, v.step, event, how)
