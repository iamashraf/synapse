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

from synapse.workers.common import guard_turn

log = logging.getLogger(__name__)
WAIT_SECONDS = 20.0  # how long the caller has to answer once the read-back has finished


def prefix_padding(session) -> float:
    """Seconds the voice-activity detector backdates the start of a turn, read from the detector the session uses."""
    return getattr(getattr(session.vad, "_opts", None), "prefix_padding_duration", 0.0)


@dataclass
class ActionOutcome:
    confirmed: bool  # the caller's yes was heard after the read-back (the action may still have been refused)
    result: dict | None  # what the action answered; {"refused": reason} when it did not run; None when not confirmed
    decided: bool = False  # the caller gave a clear yes or a clear no (False: unclear twice, silence, read-back cut off)


class ConfirmedAction(AgentTask[ActionOutcome]):
    def __init__(self, readback: str, confirm: Callable[[], Awaitable[dict]], act: Callable[[], Awaitable[dict]],
                 *, decide: Callable[[str], str], ask_again: str, wait: float | None = None):
        """decide(text) -> "yes", "no" or "unclear". On "unclear" the caller is asked once more (ask_again, a fixed
        line); a second "unclear" ends the task with nothing done."""
        # llm=None: no model step can run inside this task, whatever happens. No early reply either, so the yes
        # is never sent to a model ahead of the hook.
        super().__init__(instructions="Confirm one action by code. No model reply.", tools=[], llm=None,
                         turn_handling={"preemptive_generation": {"enabled": False}})
        self._readback, self._confirm, self._act, self._decide, self._ask_again = readback, confirm, act, decide, ask_again
        self._wait = WAIT_SECONDS if wait is None else wait  # read at run time, so a test can shorten it
        self._heard_from: float | None = None  # wall clock when the read-back finished playing; None until then
        self._watch: asyncio.Task | None = None
        self._answered = False  # one answer at a time: a second turn while the first is being handled is ignored
        self._asked_again = False

    async def on_enter(self) -> None:
        # not interruptible: consent is given only after the whole question, so a yes spoken over it is dropped
        speech = self.session.say(self._readback, allow_interruptions=False)
        self._watch = asyncio.create_task(self._listen_after(speech))

    async def _listen_after(self, speech) -> None:
        await speech
        if speech.interrupted:  # the question was cut off by code: the caller did not hear it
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
        # a turn heard before the question finished, or one that began while it was playing, is not an answer to it.
        # The detector backdates a turn's start by its prefix padding, so a yes that began as the question ended is
        # allowed that much before it; audio during the question itself was discarded by the framework.
        if self.done() or self._answered or self._heard_from is None \
                or (started is not None and started < self._heard_from - prefix_padding(self.session)):
            raise StopResponse()
        self._answered = True
        if self._watch is not None:  # the silence timer must not end the task while the answer is handled
            self._watch.cancel()
        text = new_message.text_content or ""
        guard_turn(new_message)  # as on a normal turn: flagged text is quoted data
        # the framework drops a turn that stops the response, so the caller's words are recorded here: in the task's
        # context (merged into the agent's when the task ends) and in the session history (the saved transcript)
        self._chat_ctx.items.append(new_message)
        self.session._conversation_item_added(new_message)
        verdict = self._decide(text)
        outcome = ActionOutcome(False, None)
        if verdict == "yes":
            try:
                result = await self._confirm()
                if "refused" not in result:
                    result = await self._act()
            except Exception as e:  # the type only: never the text
                log.warning("confirmed action failed: %s", type(e).__name__)
                result = {"refused": "bank unavailable"}
            outcome = ActionOutcome(True, result, True)
        elif verdict == "no":
            outcome = ActionOutcome(False, None, True)
        elif not self._asked_again:  # neither a yes nor a no: ask once more, then listen again
            self._asked_again, self._answered, self._heard_from = True, False, None
            speech = self.session.say(self._ask_again, allow_interruptions=False)
            self._watch = asyncio.create_task(self._listen_after(speech))
            raise StopResponse()
        self._finish(outcome)
        raise StopResponse()  # no model step: the answer was for code
