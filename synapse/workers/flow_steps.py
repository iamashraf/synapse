"""Turns a call-state position into what the caller's session does: which agent runs, which fixed line is said, when the
call ends. Both flow engines call it; neither builds agents or speaks on its own."""
import asyncio
import logging

from livekit.agents import AgentTask

from synapse.flow import classifier
from synapse.flow.catalogue import DEFAULT as CATALOGUE
from synapse.workers import lines
from synapse.workers.base import SynapseAgent, resolve
from synapse.workers.flow_engine import PositionView

log = logging.getLogger(__name__)
# fixed-line id -> text. The built lines (TRANSFER_LINE, READBACK, FROZEN_LINE) take arguments the worker holds and are
# spoken by the existing code, so they are not here
LINES: dict[str, str] = {i: getattr(lines, i) for i in sorted(CATALOGUE.line_ids)}


class StepRealiser:
    def __init__(self, client):
        self.client = client
        self.engine = None  # set by the engine: it provides `agent_step(step_id)`
        self.first_agent: SynapseAgent | None = None  # the agent the session starts with, when the call starts here
        self.background: set[asyncio.Task] = set()
        self._ask: dict | None = None  # the open collect: view, asks so far

    def spawn(self, coro) -> None:
        t = asyncio.create_task(coro)
        self.background.add(t)
        t.add_done_callback(self.background.discard)

    async def entered(self, step: str, after=None) -> None:
        """Tell call-state this step's entry effects are done (once its line has played, when it has one)."""
        try:
            if after is not None:
                await after
            await self.client.flow_entered(step)
        except Exception as e:  # the type only: a missed post only means a redispatch repeats the effect
            log.warning("could not post flow entered: %s", type(e).__name__)

    async def enter(self, view: PositionView, session, *, first: bool = False) -> None:
        self._ask = None
        if view.type == "agent":
            await self._agent(view, session, first)
        elif view.type == "say":
            self.spawn(self._say(view, session))
        elif view.type == "collect":
            self.spawn(self._collect(view, session))
        elif view.type == "end":
            await self._end(view, session)
        # confirm: realised by request_freeze's ConfirmedAction, which the engine hears of through the flow field.
        # action: call-state runs it and the worker only observes. Nothing else in the committed flows.

    async def _agent(self, view: PositionView, session, first: bool) -> None:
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
        if text := LINES.get(view.line):
            await session.say(text)
        session.shutdown(drain=True)

    async def _speak(self, session, line_id: str, *, repeat: bool = False) -> None:
        """Say a fixed line and wait for the speech. `repeat`: say it once more if the caller cut it off."""
        text = LINES[line_id]
        if (await session.say(text)).interrupted and repeat:
            await session.say(text)

    async def _say(self, view: PositionView, session) -> None:
        if not view.effects_done:  # a redispatch to a line already said does not say it again
            await self._speak(session, view.line, repeat=view.required)
            await self.entered(view.step)
        await self._deliver("ok", view)

    async def _collect(self, view: PositionView, session) -> None:
        if not view.effects_done:
            await self._speak(session, view.prompt_line)
            await self.entered(view.step)
        self._ask = {"view": view, "session": session, "asks": 1}

    async def heard(self, text: str) -> bool:
        """The caller's next turn, while a collect waits: a code classifier picks a label of the step's closed set (or
        `unclear`), and only that label is posted. False when no collect is open."""
        ask, self._ask = self._ask, None
        if ask is None:
            return False
        view = ask["view"]
        label = classifier.classify(text, dict(view.options))
        if label == "unclear" and ask["asks"] < view.tries:
            ask["asks"] += 1
            self._ask = ask  # open again before the line is said: the next turn may come as soon as it ends
            await self._speak(ask["session"], view.prompt_line)
            return True
        await self._deliver(label if label == "unclear" else f"choice_{label}", view)
        return True

    async def _deliver(self, event: str, view: PositionView) -> None:
        try:
            await self.engine.deliver(event)
        except Exception as e:  # the type only: a refused event leaves the call-state position as it is
            log.warning("call %s: step %s event %s not delivered: %s", self.client.call_id, view.step, event, type(e).__name__)
