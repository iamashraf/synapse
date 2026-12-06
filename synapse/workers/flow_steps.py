"""Turns a call-state position into what the caller's session does: which agent runs, which fixed line is said, when the
call ends. Both flow engines call it; neither builds agents or speaks on its own."""
import asyncio
import logging

from livekit.agents import Agent, AgentTask, StopResponse

from synapse.errlog import task_failed
from synapse.flow import classifier
from synapse.flow.catalogue import DEFAULT as CATALOGUE
from synapse.workers import lines, pace
from synapse.guard import screen
from synapse.workers.base import SynapseAgent, resolve
from synapse.workers.closing import end
from synapse.workers.common import guard_kind, guard_rules, guard_turn, record_dropped
from synapse.workers.common import guard_kind, screen
from synapse.workers.human import start_fault_handoff
from synapse.workers.flow_engine import PositionView

log = logging.getLogger(__name__)
# fixed-line id -> text. The built lines (TRANSFER_LINE, READBACK, FROZEN_LINE) take arguments the worker holds and are
# spoken by the existing code, so they are not here
LINES: dict[str, str] = {i: getattr(lines, i) for i in sorted(CATALOGUE.line_ids)}


class Holding(Agent):
    """The session's first agent when the flow starts on a step that is not an agent step (say, collect, end). It has no
    tools and never replies: the step is realised by the engine once the session has started, and the first agent step
    replaces this one. The caller's words go to the engine, which hands them to an open collect."""
    def __init__(self):
        super().__init__(instructions="Wait. The system speaks.", tools=[])

    async def on_enter(self) -> None:  # the session has started: the held-back first step is realised now
        if (engine := getattr(self.session.userdata, "engine", None)) is not None:
            await engine.session_started()

    async def on_user_turn_completed(self, turn_ctx, new_message):
        if (engine := getattr(self.session.userdata, "engine", None)) is not None:
            engine.turn_completed(new_message.text_content)
        raw = new_message.text_content or ""  # the words go to a collect only, but an injection still locks the call
        if screen(raw).flagged:
            await self.session.userdata.client.guard_flag(guard_kind(raw), guard_rules(raw))
        guard_turn(new_message, self.session.userdata.call_id)
        record_dropped(self.session, new_message)  # for the transcript only: the framework drops a stopped turn
        if getattr(self.session.userdata, "fault", None) is not None:  # a faulted call held here (a resume or the model down)
            from synapse.workers.human import fault_turn  # lazy: human's imports reach the worker modules that import this one
            fault_turn(self.session.userdata, self.session)
        raise StopResponse()


class StepRealiser:
    def __init__(self, client):
        self.client = client
        self.engine = None  # set by the engine: it provides `agent_step(step_id)`
        self.first_agent: SynapseAgent | None = None  # the agent the session starts with, when the call starts here
        self.background: set[asyncio.Task] = set()
        self._ask: dict | None = None  # the open collect: view, asks so far
        self._first: PositionView | None = None  # a first step that is not an agent: realised once the session started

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
        except Exception as e:  # the type only: a missed post only means a redispatch repeats the effect
            log.warning("could not post flow entered: %s", type(e).__name__)

    async def line_started(self, step: str) -> None:
        """Tell call-state this step's line has started playing (the console shows a read-back as playing)."""
        try:
            await self.client.flow_started(step)
        except Exception as e:  # the type only: a missed post changes nothing in the call
            log.warning("could not post flow started: %s", type(e).__name__)

    async def enter(self, view: PositionView, session, *, first: bool = False) -> None:
        if getattr(self.engine, "_stopped", False):  # halted (a fault handoff) after a LangGraph run was queued: nothing is realised
            return
        self._ask = None
        if view.step in pace.DIGIT_STEPS and session is not None and session.userdata.digit_pace is not None:
            session.userdata.digit_pace.arm()  # the caller is about to read digits
        if first and view.type != "agent" and session is None:  # no session yet to speak on: see `started`
            self.first_agent, self._first = Holding(), view
        elif view.type == "agent":
            await self._agent(view, session, first)
        elif view.type == "say":
            self.spawn(self._say(view, session))
        elif view.type == "collect":
            self.spawn(self._collect(view, session))
        elif view.type == "end":
            await self._end(view, session)
        # confirm: realised by request_freeze's ConfirmedAction, which the engine hears of through the flow field.
        # review: realised by the same tool's ReviewHold (review_hold.py); call-state moves it on a person's decision.
        # action: call-state runs it and the worker only observes. Nothing else in the committed flows.

    async def started(self, session) -> None:
        """The session has started: a first step that was held back (say, collect, end) is realised now."""
        view, self._first = self._first, None
        if view is not None:
            await self.enter(view, session)

    async def _agent(self, view: PositionView, session, first: bool) -> None:
        from synapse.workers.studio_agent import StudioRefused  # here: studio_agent imports the lost-card host
        try:
            resolve(view.agent)
        except (StudioRefused, KeyError):  # a studio agent that failed verification, or a name nothing pinned: nothing runs it
            if first:
                self.first_agent = Holding()
            await self.engine.hold("agent_mismatch")
            return
        step = self.engine.agent_step(view.step)
        if first:  # the session has not started: its start takes this agent
            self.first_agent = resolve(view.agent)(step=step)
            return
        cur = session.current_agent
        if isinstance(cur, AgentTask):  # a confirmation is running: it hands back to the agent that asked
            pass
        elif isinstance(cur, SynapseAgent) and cur.label == view.agent:  # the live agent is kept, never a second one
            if step is not None and cur._step != step:
                await cur.use_step(step)
        elif isinstance(cur, SynapseAgent) and view.path and not view.path[-1][1].startswith("handoff_"):
            await self.engine.hold("agent_mismatch")  # only a handoff changes the agent: nothing moves
            return
        else:
            session.update_agent(resolve(view.agent)(step=step, chat_ctx=cur.chat_ctx.copy()))
            return  # its on_enter reports the entry
        if not view.effects_done:  # the move was spoken by the code that made it (a transfer line, a refusal line)
            self.spawn(self.entered(view.step))

    async def entry(self, view: PositionView, session) -> None:
        """The agent just entered: its entry line, said only when the call starts at this step."""
        if view.effects_done:
            return
        text = LINES.get(view.entry_line) if view.seq == 0 and view.entry_line else None
        self.spawn(self.entered(view.step, session.say(text) if text else None))

    async def _end(self, view: PositionView, session) -> None:
        end(session, "flow_end", LINES.get(view.line))  # a lapse or turn cap that led here was noted first (flow_direct._take)

    async def _speak(self, session, line_id: str, *, repeat: bool = False) -> None:
        """Say a fixed line and wait for the speech. `repeat`: say it once more if the caller cut it off."""
        text = LINES[line_id]
        if (await session.say(text)).interrupted and repeat:
            await session.say(text)

    def _left(self, view: PositionView) -> bool:
        """The engine moved on from `view` (call-state moved it while a line played): that step acts no more."""
        return (self.engine.view.step, self.engine.view.seq) != (view.step, view.seq)

    async def _say(self, view: PositionView, session) -> None:
        if not view.effects_done:  # a redispatch to a line already said does not say it again
            await self._speak(session, view.line, repeat=view.required)
            if self._left(view):
                return
            await self.entered(view.step)
        await self._deliver("ok", view)

    async def _collect(self, view: PositionView, session) -> None:
        if not view.effects_done:
            await self._speak(session, view.prompt_line)
            if self._left(view):
                return
            await self.entered(view.step)
        if not self._left(view):
            self._ask = {"view": view, "session": session, "asks": 1}

    @property
    def listening(self) -> bool:
        return self._ask is not None

    async def heard(self, text: str) -> bool:
        """The caller's next turn, while a collect waits: a code classifier picks a label of the step's closed set (or
        `unclear`), and only that label is posted. False when no collect is open."""
        ask = self._ask
        if ask is None:
            return False
        if ask.get("ended") or ask.get("busy"):  # the closing line is playing, or an answer is posted: later turns are taken and dropped
            return True
        view = ask["view"]
        label = classifier.classify(text, dict(view.options))
        if label == "unclear" and ask["asks"] < view.tries:
            ask["asks"] += 1  # still open while the line is said: the next turn may come as soon as it ends
            await self._speak(ask["session"], view.prompt_line)
            return True
        ask["busy"] = True  # held while the answer is posted: a turn meanwhile is the step's, never the model's
        try:
            ok = await self._deliver(label if label == "unclear" else f"choice_{label}", view)
        finally:
            ask["busy"] = False
        if ok or self._left(view):
            if self._ask is ask:  # the next step may already have opened its own
                self._ask = None
            return True  # on a failure: call-state took the answer; only realising the next step failed (logged)
        # the step keeps the caller's turns: a collect answer never reaches the model
        if ask.get("failed"):  # twice: call-state cannot take the answer; the call goes to a person as a second flow hold does
            ask["ended"] = True
            start_fault_handoff(ask["session"].userdata, ask["session"])
            return True
        ask["failed"] = True
        await ask["session"].say(lines.MODEL_TROUBLE)  # "...or say that again": the repeat comes back here
        return True

    async def _deliver(self, event: str, view: PositionView) -> bool:
        try:
            await self.engine.deliver(event, at=view)
            return True
        except Exception as e:  # the type only: a refused event leaves the call-state position as it is
            log.warning("call %s: step %s event %s not delivered: %s", self.client.call_id, view.step, event, type(e).__name__)
            return False
