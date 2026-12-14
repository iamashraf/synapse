"""A spoken confirmation run by code. The system reads an action back, hears the caller's answer and does the action
itself; the model takes no part in the decision and never hears the answer. Another action reuses it with its own
read-back and callbacks."""
import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from livekit.agents import AgentTask, StopResponse

from synapse.errlog import task_failed
from synapse.workers.common import VAD_PREFIX_PADDING, guard_turn_held, held_screen, keep_held_turn, record_dropped
from synapse.workers.human import turn_hook

log = logging.getLogger(__name__)
WAIT_SECONDS = 20.0  # chat: the reply is typed
VOICE_WAIT_SECONDS = 8.0  # voice: longer silence after a spoken question is dead air on the line
# Quiet needed before the reply is judged: a confirmed action is a bank action, so a short pause before "but not that one" must not commit "yes" alone.
ANSWER_MIN_DELAY = 1.0
ANSWER_MAX_DELAY = 1.5
# After a yes, speech that starts again is awaited and judged whole; unfinished after HOLD_MAX: nothing is done and the caller is asked again.
HOLD_MAX = 4.0
HOLD_SETTLE = 0.3


@dataclass
class ActionOutcome:
    confirmed: bool  # the action may still have been refused
    result: dict | None  # {"refused": reason} when it did not run; None when not confirmed
    decided: bool = False  # a clear yes or a clear no


class ConfirmedAction(AgentTask[ActionOutcome]):
    def __init__(self, readback: str, confirm: Callable[[], Awaitable[dict]], act: Callable[[], Awaitable[dict]],
                 *, decide: Callable[[str], str], ask_again: str, wait: float | None = None, channel: str = "voice",
                 on_playing: Callable[[], None] | None = None):
        """decide(text) -> "yes", "no" or "unclear". On "unclear" the caller is asked once more (ask_again, a fixed
        line); a second "unclear" ends the task with nothing done. on_playing() is called once, when the read-back's
        own audio starts (not while an earlier line still plays)."""
        super().__init__(instructions="Confirm one action by code. No model reply.", tools=[], llm=None,
                         turn_handling={"preemptive_generation": {"enabled": False},
                                        **({} if channel == "chat" else {"endpointing": {"min_delay": ANSWER_MIN_DELAY, "max_delay": ANSWER_MAX_DELAY}})})
        self._readback, self._confirm, self._act, self._decide, self._ask_again = readback, confirm, act, decide, ask_again
        self._on_playing = on_playing
        self._wait = wait if wait is not None else WAIT_SECONDS if channel == "chat" else VOICE_WAIT_SECONDS
        self._heard_from: float | None = None  # wall clock when the read-back finished playing; None until then
        self._watch: asyncio.Task | None = None
        self._answered = False  # one answer at a time
        self._asked_again = False
        self._heard: list[tuple[bool, str]] = []
        self._last_activity = 0.0  # loop time of the last transcript or change of the caller's speaking state
        self._heard_event = asyncio.Event()  # set with each of those, so a wait wakes on speech rather than polling
        self._spoke_at: float | None = None

    def _on_activity(self, ev) -> None:
        if hasattr(ev, "transcript"):
            self._heard.append((ev.is_final, (ev.transcript or "").strip()))
        elif getattr(ev, "new_state", None) == "speaking":
            self._spoke_at = ev.created_at
        self._last_activity = asyncio.get_running_loop().time()
        self._heard_event.set()

    async def _caller_resumed(self, base: int) -> tuple[bool, str] | None:
        """None when the caller is quiet and nothing new was transcribed since `base`. Otherwise waits (at most HOLD_MAX)
        for that speech to end and be transcribed: (True, its words) or (False, "") when it did not settle in time."""
        if self.session.user_state != "speaking" and len(self._heard) == base:
            return None
        loop = asyncio.get_running_loop()
        end = loop.time() + HOLD_MAX
        while (now := loop.time()) < end:
            new = self._heard[base:]
            words = [t for final, t in new if final and t]
            quiet = self.session.user_state != "speaking" and words and new[-1][0]
            if quiet and now - self._last_activity >= HOLD_SETTLE:
                return True, " ".join(words)
            self._heard_event.clear()  # no await since the check, so no speech is missed between the two
            try:
                await asyncio.wait_for(self._heard_event.wait(), min(end - now, self._last_activity + HOLD_SETTLE - now) if quiet else end - now)
            except TimeoutError:
                pass
        return False, ""

    async def on_enter(self) -> None:
        self.session.on("user_input_transcribed", self._on_activity)
        self.session.on("user_state_changed", self._on_activity)
        # not interruptible: consent is given only after the whole question
        speech = self.session.say(self._readback, allow_interruptions=False)
        if self._on_playing is not None:
            self._when_playing(speech, self._on_playing)
        self._watch = asyncio.create_task(self._listen_after(speech))
        self._watch.add_done_callback(task_failed("confirmation listen"))

    def _when_playing(self, speech, then: Callable[[], None]) -> None:
        """then() once `speech` starts playing: the session turns to speaking while it is the current speech."""
        def state(ev) -> None:
            if ev.new_state == "speaking" and self.session.current_speech is speech:
                self.session.off("agent_state_changed", state)
                then()
        self.session.on("agent_state_changed", state)
        speech.add_done_callback(lambda _: self.session.off("agent_state_changed", state))

    async def _listen_after(self, speech) -> None:
        await speech
        if speech.interrupted:
            return self._finish(ActionOutcome(False, None))
        self._heard_from = time.time()
        await asyncio.sleep(self._wait)
        self._finish(ActionOutcome(False, None))

    def _unlisten(self) -> None:
        for event in ("user_input_transcribed", "user_state_changed"):
            self.session.off(event, self._on_activity)

    def _finish(self, outcome: ActionOutcome) -> None:
        if self.done():
            return
        self._unlisten()
        if self._watch is not None and self._watch is not asyncio.current_task():
            self._watch.cancel()
        self.complete(outcome)

    @turn_hook
    async def on_user_turn_completed(self, turn_ctx, new_message) -> None:
        started = (new_message.metrics or {}).get("started_speaking_at")
        # a turn that began while the question was playing is not an answer to it (VAD_PREFIX_PADDING allows for the detector's backdating)
        if self.done() or self._answered or self._heard_from is None or _faulted(self.session) \
                or (started is not None and started < self._heard_from - VAD_PREFIX_PADDING
                    and (self._spoke_at is None or self._spoke_at < self._heard_from)):
            guard_turn_held(new_message, self.session.userdata)
            record_dropped(self.session, new_message)
            raise StopResponse()
        self._answered = True
        try:
            await self._handle_answer(new_message)
        except StopResponse:
            raise
        except Exception as e:  # without this the task could never end and the freeze lock stays held
            log.warning("confirmation answer handling failed: %s", type(e).__name__)
            self._finish(ActionOutcome(False, None))
            raise StopResponse()

    async def _screen(self, message, raw: str) -> bool:
        """Screen the turn under the call's remembered policy; a flagged turn is reported at the level that holds it."""
        deps = self.session.userdata
        flagged = guard_turn_held(message, deps)
        if flagged:
            found = held_screen(deps, raw)
            await deps.client.guard_flag(found.kind, found.reasons)
        return flagged

    async def _handle_answer(self, new_message) -> None:
        self.session.userdata.evidence.turn_ended(new_message)
        if self._watch is not None:
            self._watch.cancel()
        base = 1 + max((i for i, (final, _) in enumerate(self._heard) if final), default=-1)
        # decided by code on the raw words, stored masked; a flagged turn is judged quoted
        raw = new_message.text_content or ""
        flagged = await self._screen(new_message, raw)
        verdict = self._decide((new_message.text_content or "") if flagged else raw)
        if verdict == "yes":
            more = await self._caller_resumed(base)
            if more is not None:
                raw = f"{raw} {more[1]}".strip()
                new_message.content = [raw]
                flagged = await self._screen(new_message, raw)
                verdict = self._decide((new_message.text_content or "") if flagged else raw) if more[0] else "unclear"
        # the framework drops a turn that stops the response: record the caller's words here
        keep_held_turn(self, new_message)
        outcome = ActionOutcome(False, None)
        if verdict == "yes":
            try:
                result = await self._confirm()
                if "refused" not in result and not _faulted(self.session):
                    result = await self._act()
            except Exception as e:
                log.warning("confirmed action failed: %s", type(e).__name__)
                result = {"refused": "unavailable"}
            outcome = ActionOutcome(False, None) if _faulted(self.session) else ActionOutcome(True, result, True)
        elif verdict == "no":
            outcome = ActionOutcome(False, None, True)
        elif not self._asked_again:
            self._asked_again, self._answered, self._heard_from = True, False, None
            speech = self.session.say(self._ask_again, allow_interruptions=False)
            self._watch = asyncio.create_task(self._listen_after(speech))
            self._watch.add_done_callback(task_failed("confirmation listen"))
            raise StopResponse()
        self._finish(outcome)
        raise StopResponse()


def _faulted(session) -> bool:
    """A fault handed the call to a person: the assistant acts on no answer from then on."""
    return getattr(session.userdata, "fault", None) is not None
