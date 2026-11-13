"""A spoken confirmation run by code. The system reads an action back, hears the caller's answer and does the action
itself; the model takes no part in the decision and never hears the answer.

Pattern: livekit-agents `AgentTask` (voice/agent.py, Apache-2.0). Generic: another action reuses it with its own
read-back and callbacks."""
import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from livekit.agents import AgentTask, StopResponse

from synapse.workers.common import is_yes

log = logging.getLogger(__name__)
WAIT_SECONDS = 20.0  # how long the caller has to answer once the read-back has finished


@dataclass
class ActionOutcome:
    confirmed: bool  # the caller's yes was heard after the read-back (the action may still have been refused)
    result: dict | None  # what the action answered; {"refused": reason} when it did not run; None when not confirmed


class ConfirmedAction(AgentTask[ActionOutcome]):
    def __init__(self, readback: str, confirm: Callable[[], Awaitable[dict]], act: Callable[[], Awaitable[dict]],
                 *, wait: float | None = None):
        # llm=None: no model step can run inside this task, whatever happens. No early reply either, so the yes
        # is never sent to a model ahead of the hook.
        super().__init__(instructions="Confirm one action by code. No model reply.", tools=[], llm=None,
                         turn_handling={"preemptive_generation": {"enabled": False}})
        self._readback, self._confirm, self._act = readback, confirm, act
        self._wait = WAIT_SECONDS if wait is None else wait  # read at run time, so a test can shorten it
        self._heard_from: float | None = None  # wall clock when the read-back finished playing; None until then
        self._watch: asyncio.Task | None = None
        self._answered = False  # one answer only: a second turn while the first is being acted on is ignored

    async def on_enter(self) -> None:
        # not interruptible: consent is given only after the whole question, so a yes spoken over it is dropped
        speech = self.session.say(self._readback, allow_interruptions=False)
        self._watch = asyncio.create_task(self._after_readback(speech))

    async def _after_readback(self, speech) -> None:
        await speech
        if speech.interrupted:  # the read-back was cut off by code: the caller did not hear the question
            return self._finish(ActionOutcome(False, None))
        self._heard_from = time.time()
        await asyncio.sleep(self._wait)  # silence: the confirmation lapses
        self._finish(ActionOutcome(False, None))

    def _finish(self, outcome: ActionOutcome) -> None:
        if self.done():
            return
        if self._watch is not None and self._watch is not asyncio.current_task():
            self._watch.cancel()
        self.complete(outcome)

    async def on_user_turn_completed(self, turn_ctx, new_message) -> None:
        started = (new_message.metrics or {}).get("started_speaking_at")
        # a turn heard before the read-back finished, or one that began while it was playing, is not an answer to it
        if self.done() or self._answered or self._heard_from is None \
                or (started is not None and started < self._heard_from):
            raise StopResponse()
        self._answered = True
        if self._watch is not None:  # the silence timer must not end the task while the action runs
            self._watch.cancel()
        outcome = ActionOutcome(False, None)
        if is_yes(new_message.text_content):
            try:
                result = await self._confirm()
                if "refused" not in result:
                    result = await self._act()
            except Exception as e:  # the type only: never the text
                log.warning("confirmed action failed: %s", type(e).__name__)
                result = {"refused": "bank unavailable"}
            outcome = ActionOutcome(True, result)
        self._finish(outcome)
        raise StopResponse()  # no model step: the answer was for code
