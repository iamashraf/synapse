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

from synapse.errlog import task_failed
from synapse.workers.common import VAD_PREFIX_PADDING, guard_kind, guard_rules, guard_turn, record_dropped

log = logging.getLogger(__name__)
WAIT_SECONDS = 20.0  # how long the caller has to answer once the read-back has finished
# Seconds of silence, counted from the true end of the caller's speech (the library backdates the end by the detector's
# own silence, agent_activity.py on_end_of_speech), before the confirmation treats the reply as finished. The session's
# 0.3 s (and the detector's 0.40 s) commit "yes" alone when the caller pauses for about 0.6 s before "but not that one";
# a freeze is a bank action, so here the reply is judged only after a full second of quiet and any speech inside that
# second joins the same turn. The task has its own activity, which resolves its endpointing from this override over the
# session's (agent_activity.py, the endpointing property) and ends with the task, so the call's normal turns keep 0.3 s.
# Cost: the confirmation turn only, about 0.35 to 0.6 s later than a normal turn.
ANSWER_MIN_DELAY = 1.0
# A short answer (yes/no here, the spoken customer ID in verify.py) waits at most 1.5 s, not the session's 2.5 s, when
# the turn detector scores it unfinished; the session's max_delay is unchanged.
ANSWER_MAX_DELAY = 1.5
# Defence for a longer pause: after a yes, if the caller is speaking again the action waits for that speech and judges
# the whole. The wait is bounded: when the speech has not finished and been transcribed in HOLD_MAX seconds, nothing is
# done and the caller is asked again. HOLD_SETTLE: quiet needed after the last transcript or state change.
HOLD_MAX = 4.0
HOLD_SETTLE = 0.3


@dataclass
class ActionOutcome:
    confirmed: bool  # the caller's yes was heard after the read-back (the action may still have been refused)
    result: dict | None  # what the action answered; {"refused": reason} when it did not run; None when not confirmed
    decided: bool = False  # the caller gave a clear yes or a clear no (False: unclear twice, silence, read-back cut off)


class ConfirmedAction(AgentTask[ActionOutcome]):
    def __init__(self, readback: str, confirm: Callable[[], Awaitable[dict]], act: Callable[[], Awaitable[dict]],
                 *, decide: Callable[[str], str], ask_again: str, wait: float | None = None, channel: str = "voice",
                 on_playing: Callable[[], None] | None = None):
        """decide(text) -> "yes", "no" or "unclear". On "unclear" the caller is asked once more (ask_again, a fixed
        line); a second "unclear" ends the task with nothing done. on_playing() is called once, when the read-back's
        own audio starts (not while an earlier line still plays)."""
        # llm=None: no model step can run inside this task, whatever happens. No early reply either, so the yes
        # is never sent to a model ahead of the hook.
        super().__init__(instructions="Confirm one action by code. No model reply.", tools=[], llm=None,
                         turn_handling={"preemptive_generation": {"enabled": False},
                                        # a typed answer has no endpointing: the slower wait is for speech only
                                        **({} if channel == "chat" else {"endpointing": {"min_delay": ANSWER_MIN_DELAY, "max_delay": ANSWER_MAX_DELAY}})})
        self._readback, self._confirm, self._act, self._decide, self._ask_again = readback, confirm, act, decide, ask_again
        self._on_playing = on_playing
        self._wait = WAIT_SECONDS if wait is None else wait  # read at run time, so a test can shorten it
        self._heard_from: float | None = None  # wall clock when the read-back finished playing; None until then
        self._watch: asyncio.Task | None = None
        self._answered = False  # one answer at a time: a second turn while the first is being handled is ignored
        self._asked_again = False
        self._heard: list[tuple[bool, str]] = []  # (is_final, text) of every transcript the session reported
        self._last_activity = 0.0  # loop time of the last transcript or change of the caller's speaking state
        self._spoke_at: float | None = None  # wall clock when the caller last started speaking

    def _on_activity(self, ev) -> None:
        if hasattr(ev, "transcript"):
            self._heard.append((ev.is_final, (ev.transcript or "").strip()))
        elif getattr(ev, "new_state", None) == "speaking":
            self._spoke_at = ev.created_at
        self._last_activity = asyncio.get_running_loop().time()

    async def _caller_resumed(self, base: int) -> tuple[bool, str] | None:
        """None when the caller is quiet and nothing new was transcribed since `base`. Otherwise waits (at most HOLD_MAX)
        for that speech to end and be transcribed: (True, its words) or (False, "") when it did not settle in time."""
        if self.session.user_state != "speaking" and len(self._heard) == base:
            return None
        loop = asyncio.get_running_loop()
        end = loop.time() + HOLD_MAX
        while loop.time() < end:
            new = self._heard[base:]
            words = [t for final, t in new if final and t]
            if self.session.user_state != "speaking" and words and new[-1][0] and loop.time() - self._last_activity >= HOLD_SETTLE:
                return True, " ".join(words)
            await asyncio.sleep(0.05)
        return False, ""

    async def on_enter(self) -> None:
        self.session.on("user_input_transcribed", self._on_activity)
        self.session.on("user_state_changed", self._on_activity)
        # not interruptible: consent is given only after the whole question, so a yes spoken over it is dropped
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
        if speech.interrupted:  # the question was cut off by code: the caller did not hear it
            return self._finish(ActionOutcome(False, None))
        self._heard_from = time.time()
        await asyncio.sleep(self._wait)  # silence: the confirmation lapses
        self._finish(ActionOutcome(False, None))

    def _finish(self, outcome: ActionOutcome) -> None:
        if self.done():
            return
        for event in ("user_input_transcribed", "user_state_changed"):
            self.session.off(event, self._on_activity)
        if self._watch is not None and self._watch is not asyncio.current_task():
            self._watch.cancel()
        self.complete(outcome)

    async def on_user_turn_completed(self, turn_ctx, new_message) -> None:
        started = (new_message.metrics or {}).get("started_speaking_at")
        # a turn heard before the question finished, or one that began while it was playing, is not an answer to it.
        # The detector backdates a turn's start by its prefix padding, so a yes that began as the question ended is
        # allowed that much before it (VAD_PREFIX_PADDING, which also configures the detector); audio during the
        # question itself was discarded by the framework. That discarded speech still sets the detector's turn start, which
        # nothing commits or clears, so a later turn can carry it: speech that started again after the question is an answer.
        if self.done() or self._answered or self._heard_from is None or _faulted(self.session) \
                or (started is not None and started < self._heard_from - VAD_PREFIX_PADDING
                    and (self._spoke_at is None or self._spoke_at < self._heard_from)):
            guard_turn(new_message, self.session.userdata.call_id)  # not an answer, but the caller said it: masked, for the transcript only
            record_dropped(self.session, new_message)
            raise StopResponse()
        self._answered = True
        try:
            await self._handle_answer(new_message)
        except StopResponse:
            raise
        except Exception as e:  # the silence timer is off: without this the task could never end and the freeze lock stays held
            log.warning("confirmation answer handling failed: %s", type(e).__name__)
            self._finish(ActionOutcome(False, None))
            raise StopResponse()

    async def _handle_answer(self, new_message) -> None:
        self.session.userdata.evidence.turn_ended(new_message)  # the confirmation's own answer is timed from here
        if self._watch is not None:  # the silence timer must not end the task while the answer is handled
            self._watch.cancel()
        # the committed reply's own transcript is the last final one: anything reported after it is new speech
        base = 1 + max((i for i, (final, _) in enumerate(self._heard) if final), default=-1)
        # decided by code on the raw words ("yes, the one ending 4821"), stored masked; a flagged turn is judged quoted, as before
        raw = new_message.text_content or ""
        flagged = guard_turn(new_message, self.session.userdata.call_id)  # as on a normal turn: masked, and flagged text is quoted data
        if flagged:
            await self.session.userdata.client.guard_flag(guard_kind(raw), guard_rules(raw))
        verdict = self._decide((new_message.text_content or "") if flagged else raw)
        if verdict == "yes":  # defence in depth: nothing is acted on while the caller is still talking
            more = await self._caller_resumed(base)
            if more is not None:  # judged as a whole: the committed reply plus what came after it
                raw = f"{raw} {more[1]}".strip()
                new_message.content = [raw]
                flagged = guard_turn(new_message, self.session.userdata.call_id)
                if flagged:
                    await self.session.userdata.client.guard_flag(guard_kind(raw), guard_rules(raw))
                verdict = self._decide((new_message.text_content or "") if flagged else raw) if more[0] else "unclear"
        # the framework drops a turn that stops the response, so the caller's words are recorded here: in the task's
        # context (merged into the agent's when the task ends) and in the session history (the saved transcript)
        self._chat_ctx.items.append(new_message)
        self.session._conversation_item_added(new_message)
        outcome = ActionOutcome(False, None)
        if verdict == "yes":
            try:
                result = await self._confirm()
                if "refused" not in result and not _faulted(self.session):  # re-checked just before the action runs
                    result = await self._act()
            except Exception as e:  # the type only: never the text
                log.warning("confirmed action failed: %s", type(e).__name__)
                result = {"refused": "bank unavailable"}
            # a fault handed the call to a person while the yes was checked: nothing ran and nothing more is said
            outcome = ActionOutcome(False, None) if _faulted(self.session) else ActionOutcome(True, result, True)
        elif verdict == "no":
            outcome = ActionOutcome(False, None, True)
        elif not self._asked_again:  # neither a yes nor a no: ask once more, then listen again
            self._asked_again, self._answered, self._heard_from = True, False, None
            speech = self.session.say(self._ask_again, allow_interruptions=False)
            self._watch = asyncio.create_task(self._listen_after(speech))
            self._watch.add_done_callback(task_failed("confirmation listen"))
            raise StopResponse()
        self._finish(outcome)
        raise StopResponse()  # no model step: the answer was for code


def _faulted(session) -> bool:
    """A fault handed the call to a person (human.start_fault_handoff): the assistant acts on no answer from then on."""
    return getattr(session.userdata, "fault", None) is not None
