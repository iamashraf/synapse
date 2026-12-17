"""Turns a call-state position into what the caller's session does: which agent runs, which fixed line is said, when the
call ends."""
import asyncio
import logging
from dataclasses import dataclass

from livekit.agents import Agent, AgentTask, StopResponse

from synapse.errlog import task_failed
from synapse.flow import classifier
from synapse.flow.catalogue import DEFAULT as CATALOGUE
from synapse.workers import lines, pace
from synapse.workers.base import SynapseAgent, resolve
from synapse.workers.closing import end
from synapse.workers.common import guard_turn_held, held_screen, record_dropped
from synapse.workers.human import queued_now, speak_answer, start_fault_handoff, turn_hook
from synapse.workers.flow_engine import PositionView

log = logging.getLogger(__name__)
# fixed-line id -> text; lines built from arguments are not here
LINES: dict[str, str] = {i: getattr(lines, i) for i in sorted(CATALOGUE.line_ids)}


class Holding(Agent):
    """The session's first agent when the flow starts on a step that is not an agent step. It has no tools and never
    replies; the first agent step replaces it. The caller's words go to the engine, which hands them to an open collect."""
    def __init__(self):
        super().__init__(instructions="Wait. The system speaks.", tools=[])

    async def on_enter(self) -> None:
        if (engine := getattr(self.session.userdata, "engine", None)) is not None:
            await engine.session_started()

    @turn_hook
    async def on_user_turn_completed(self, turn_ctx, new_message):
        if (engine := getattr(self.session.userdata, "engine", None)) is not None:
            engine.turn_completed(new_message.text_content)
        raw = new_message.text_content or ""
        if (found := held_screen(self.session.userdata, raw)).flagged:
            await self.session.userdata.client.guard_flag(found.kind, found.reasons)
        guard_turn_held(new_message, self.session.userdata)
        record_dropped(self.session, new_message)
        if getattr(self.session.userdata, "fault", None) is not None:
            from synapse.workers.human import fault_turn
            fault_turn(self.session.userdata, self.session)
        raise StopResponse()


TASK_POLL = 0.1  # seconds between looks at whether a task (a read-back, a review hold) still has the session


@dataclass
class _Ask:
    """An open collect: its step, the session, and how many asks were made."""
    view: PositionView
    session: object
    asks: int = 1
    busy: bool = False
    failed: bool = False
    ended: bool = False


class StepRealiser:
    def __init__(self, client, humans: bool = False):
        """humans: the request_human tool on every agent this builds (ESCALATION_HUMANS), whatever the step's edges."""
        self.client = client
        self.humans = humans
        self._task_wait = False  # a waiter for the end of the task that has the session is running
        self.engine = None  # set by the engine
        self.first_agent: SynapseAgent | None = None
        self.background: set[asyncio.Task] = set()
        self._ask: _Ask | None = None  # the open collect
        self._first: PositionView | None = None  # a first step that is not an agent, held until the session starts

    def spawn(self, coro) -> None:
        t = asyncio.create_task(coro)
        self.background.add(t)
        t.add_done_callback(self.background.discard)
        t.add_done_callback(task_failed("flow step task"))

    async def entered(self, step: str, after=None) -> None:
        """Tell call-state this step's entry effects are done (once its line has played, when it has one)."""
        try:
            if after is not None:
                await after
            await self.client.flow_entered(step)
        except Exception as e:
            log.warning("could not post flow entered: %s", type(e).__name__)

    async def line_started(self, step: str) -> None:
        """Tell call-state this step's line has started playing."""
        try:
            await self.client.flow_started(step)
        except Exception as e:
            log.warning("could not post flow started: %s", type(e).__name__)

    async def enter(self, view: PositionView, session, *, first: bool = False) -> None:
        if getattr(self.engine, "_stopped", False):
            return
        self._ask = None
        if view.step in pace.DIGIT_STEPS and session is not None and session.userdata.digit_pace is not None:
            session.userdata.digit_pace.arm()
        if first and view.type != "agent" and session is None:
            self.first_agent, self._first = Holding(), view
        elif view.type == "agent":
            await self._agent(view, session, first)
        elif view.type == "say":
            self.spawn(self._say(view, session))
        elif view.type == "collect":
            self.spawn(self._collect(view, session))
        elif view.type == "end":
            await self._end(view, session)
        elif view.type == "escalate":
            self.spawn(self._escalate(view, session))
        # confirm and review are realised by request_freeze (ConfirmedAction, ReviewHold); action by call-state.

    async def started(self, session) -> None:
        """The session has started: a first step that was held back (say, collect, end) is realised now."""
        view, self._first = self._first, None
        if view is not None:
            await self.enter(view, session)

    async def _agent(self, view: PositionView, session, first: bool, *, post: bool = True) -> None:
        from synapse.workers.defined_agent import Refused
        try:
            agent = resolve(view.agent)
        except (Refused, KeyError):
            if first:
                self.first_agent = Holding()
            await self.engine.hold("agent_mismatch")
            return
        step = self.engine.agent_step(view.step)
        if first:
            self.first_agent = agent(step=step, humans=self.humans)
            return
        cur = session.current_agent
        if isinstance(cur, AgentTask):
            self._after_task(session)
        elif isinstance(cur, SynapseAgent) and cur.label == view.agent:
            if step is not None and cur._step != step:
                await cur.use_step(step)
        # handoff_<agent> within a flow, or `handoff`: a call step started the next flow on this step
        elif isinstance(cur, SynapseAgent) and view.path and not view.path[-1][1].startswith("handoff"):
            await self.engine.hold("agent_mismatch")
            return
        else:
            session.update_agent(agent(step=step, chat_ctx=cur.chat_ctx.copy(), humans=self.humans))
            return
        if post and not view.effects_done:
            self.spawn(self.entered(view.step))

    def _after_task(self, session) -> None:
        """A task has the session, so the agent under it cannot be replaced now. The position may have moved to another
        agent's step meanwhile (a freeze whose run routes to another flow): it is realised once the task is over, so that
        agent never stays on a step it does not serve. One waiter at a time."""
        if not self._task_wait:
            self._task_wait = True
            self.spawn(self._realign(session))

    async def _realign(self, session) -> None:
        try:
            while isinstance(session.current_agent, AgentTask) and not getattr(self.engine, "_stopped", False):
                await asyncio.sleep(TASK_POLL)
        finally:
            self._task_wait = False
        view = self.engine.view
        if view.type == "agent" and not getattr(self.engine, "_stopped", False):
            await self._agent(view, session, False, post=False)

    async def entry(self, view: PositionView, session) -> None:
        """The agent just entered: its entry line, said only when the call starts at this step. A start step with none
        (the builder drafts flows without one) gets the greeting, as a call with no flow does: a call never opens in silence."""
        if view.effects_done:
            return
        text = LINES.get(view.entry_line or "GREETING") if view.seq == 0 else None
        if view.seq == 0 and text is None:  # an entry_line that is no fixed line: the greeting, never silence
            log.warning("call %s: unknown entry line for step %s", self.client.call_id, view.step)
            text = LINES["GREETING"]
        # a chat opens with the caller's own message, so a greeting could only land below it
        if text == LINES["GREETING"] and getattr(getattr(session, "userdata", None), "channel", None) == "chat":
            text = None
        self.spawn(self.entered(view.step, session.say(text) if text else None))

    async def _end(self, view: PositionView, session) -> None:
        end(session, "flow_end", LINES.get(view.line))

    async def _escalate(self, view: PositionView, session) -> None:
        """An escalate step reached by any move but handoff_human or over_limit (a `when` route, an error edge): nobody has
        queued the caller yet, so code does and says call-state's lines. Those two come after /escalate, which queued already.
        Nobody can come, or call-state is down: the fault handoff, never an end."""
        deps = session.userdata
        if view.effects_done or (view.path and view.path[-1][1] in ("handoff_human", "over_limit")) or getattr(deps, "mode", "active") != "active":
            return
        try:
            answer = await deps.client.escalate("flow_step", "flow", None)
        except Exception as e:
            log.warning("call %s: escalate step not queued: %s", self.client.call_id, type(e).__name__)
            answer = await queued_now(deps)
        if answer is None or speak_answer(deps, session, answer, only=True):
            start_fault_handoff(deps, session)
            return
        await self.entered(view.step)

    async def _speak(self, session, line_id: str, *, repeat: bool = False) -> None:
        """Say a fixed line and wait for the speech. `repeat`: say it once more if the caller cut it off."""
        text = LINES[line_id]
        if (await session.say(text)).interrupted and repeat:
            await session.say(text)

    def _left(self, view: PositionView) -> bool:
        """The engine moved on from `view`: that step acts no more."""
        return (self.engine.view.step, self.engine.view.seq) != (view.step, view.seq)

    async def _say(self, view: PositionView, session) -> None:
        if not view.effects_done:
            await self._speak(session, view.line, repeat=view.required)
            if self._left(view):
                return
            await self.entered(view.step)
        # one retry, then a person: a say whose ok never posts would park the flow in silence
        if not (await self._deliver("ok", view) or self._left(view) or await self._deliver("ok", view) or self._left(view)):
            start_fault_handoff(session.userdata, session)

    async def _collect(self, view: PositionView, session) -> None:
        if not view.effects_done:
            await self._speak(session, view.prompt_line)
            if self._left(view):
                return
            await self.entered(view.step)
        if not self._left(view):
            self._ask = _Ask(view, session)

    @property
    def listening(self) -> bool:
        return self._ask is not None

    async def heard(self, text: str) -> bool:
        """The caller's next turn, while a collect waits: a code classifier picks a label of the step's closed set (or
        `unclear`), and only that label is posted. False when no collect is open."""
        ask = self._ask
        if ask is None:
            return False
        if ask.ended or ask.busy:
            return True
        view = ask.view
        label = classifier.classify(text, dict(view.options))
        if label == "unclear" and ask.asks < view.tries:
            ask.asks += 1
            await self._speak(ask.session, view.prompt_line)
            return True
        ask.busy = True  # a turn meanwhile is the step's, never the model's
        try:
            ok = await self._deliver(label if label == "unclear" else f"choice_{label}", view)
        finally:
            ask.busy = False
        if ok or self._left(view):
            if self._ask is ask:
                self._ask = None
            return True
        if ask.failed:
            ask.ended = True
            start_fault_handoff(ask.session.userdata, ask.session)
            return True
        ask.failed = True
        await ask.session.say(lines.MODEL_TROUBLE)
        return True

    async def _deliver(self, event: str, view: PositionView) -> bool:
        try:
            await self.engine.deliver(event, at=view)
            return True
        except Exception as e:
            log.warning("call %s: step %s event %s not delivered: %s", self.client.call_id, view.step, event, type(e).__name__)
            return False
