"""Verification by voice and spoken date of birth, run by code: two AgentTasks in a TaskGroup that never call the model.

The caller's audio is copied into memory only while the voice step runs (8 s at most), turned into an embedding and
dropped. The date of birth is cut out of the transcript stream (secret.divert_secret). What the caller hears is a fixed
line from lines.py. What the caller is verified as comes only from call-state's record, never from speech or a task
result. Nothing here proves the voice is live: a recording or cloned voice of the customer matches. Pattern:
livekit-agents `AgentTask` and `TaskGroup` (Apache-2.0)."""
import asyncio
import logging
import os
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

import numpy as np

from livekit import rtc
from livekit.agents import Agent, AgentTask, StopResponse
from livekit.agents.beta.workflows import TaskGroup
from synapse import tiers
from synapse.envcfg import env_setting
from synapse.guard import screen
from synapse.knowledge.answers import asks_for_human
from synapse.voiceprint.features import to_16k_mono, trim_silence
from synapse.workers import lines
from synapse.workers.confirm import ANSWER_MAX_DELAY
from synapse.workers.human import turn_hook
from synapse.workers.secret import PLACEHOLDER, divert_secret, parse_spoken_dob

if TYPE_CHECKING:
    from synapse.workers.base import CallDeps

log = logging.getLogger(__name__)
QUIET, HOLD = 2.0, 4.0  # after an outcome: seconds of quiet to wait for, and the most it waits past the playout
ENROL_CLIPS, ENROL_MIN_SECONDS = 3, 3.0  # clips of the caller's voice averaged into one template, and the least seconds each holds
MAX_MISSES = 3  # unparseable answers one step accepts before it gives up
CHECK_WAIT = 3.0  # seconds a voice or date check may take (as lookup.STATUS_WAIT); past it the step fails closed (_guarded)
_NO_REPLY = {"preemptive_generation": {"enabled": False}}

_DIGITS = {w: str(i) for i, w in enumerate(["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"])}
_OH = {"oh", "o"}
_REPEAT = {"double": 2, "triple": 3}
_NOT_VERIFIED = ("not verified. A chat has no keypad: tell the caller they can try again here in the chat (call verify_caller "
                 "again when they ask) or ask for a person. Never ask for the details in a message.")
_NOT_VERIFIED_VOICE = ("not verified: use the keypad on the page. Tell the caller: tap Enter PIN, type the customer ID, the last four "
                       "digits of the card and the PIN, press Send PIN, then say done. Never ask for them aloud.")
_KEYPAD_TOLD = ("not verified: the caller has just been told how to use the keypad on the page and to say when they are done. "
                "Do not repeat it.")
_LEFT = "not verified: the caller stopped verifying and wants to finish the call. Do not ask them to verify again."
_PERSON = "not verified: the caller asked for a person instead of verifying. Do not ask them to verify again."
# the caller giving up in a step, decided by code from the words the step keeps out of the stream; read only when no ID
# or date was found in the turn
_LEAVE = re.compile(r"\b(?:good ?bye|bye|that'?s (?:all|everything)\b(?! right)|that is (?:all|everything)\b(?! right)|never ?mind|"
                    r"forget it|don'?t (?:want|need) to (?:verify|do this|carry on)|i'?ll call (?:you )?back)\b", re.I)


def leaving(text: str) -> Literal["person", "left"] | None:
    """What the caller asked for instead of answering a verification step: a person, to stop, or neither (None)."""
    return "person" if asks_for_human(text) else "left" if _LEAVE.search(text) else None


def parse_customer_id(text: str) -> str | None:
    """"C" plus four digits from speech or typing, or None. A closed grammar: the only run of digit words or digits in
    the text must be exactly four long ("oh" counts as zero inside a run). Every other word is ignored; three digits,
    five digits or two separate runs give None."""
    runs: list[list[str]] = [[]]
    times = 1
    for t in re.sub(r"[^a-z0-9]+", " ", text.lower()).split():
        if t in _REPEAT:  # "double four" is two fours inside a run; before a non-digit it is just a word
            times = _REPEAT[t]
            continue
        n, times = times, 1
        if (m := re.fullmatch(r"c(\d+)", t)):
            t = m[1]
        if t.isdigit():
            runs[-1].extend(t * n if len(t) == 1 else t)
        elif t in _DIGITS:
            runs[-1].extend(_DIGITS[t] * n)
        elif t in _OH and runs[-1]:
            runs[-1].extend("0" * n)
        else:
            runs.append([])
    runs = [r for r in runs if r]
    return "C" + "".join(runs[0]) if len(runs) == 1 and len(runs[0]) == 4 else None


class VoiceCapture:
    """The newest MAX_SECONDS of the caller's audio as mono int16, in memory only. No method writes or logs it."""

    MAX_SECONDS = 8

    def __init__(self) -> None:
        self._ring = np.zeros(0, np.int16)  # fixed size: a frame is written in place, the oldest audio overwritten
        self._n = self._head = 0  # samples held; where the next one goes
        self._snap: np.ndarray | None = None
        self._rate = 0

    def feed(self, frame: rtc.AudioFrame) -> None:
        pcm = np.frombuffer(frame.data, np.int16).reshape(-1, frame.num_channels).mean(axis=1).astype(np.int16)
        if frame.sample_rate != self._rate:
            self.clear()
            self._rate = frame.sample_rate
            self._ring = np.zeros(self.MAX_SECONDS * self._rate, np.int16)
        cap = len(self._ring)
        pcm = pcm[-cap:]
        first = min(len(pcm), cap - self._head)
        self._ring[self._head:self._head + first] = pcm[:first]
        self._ring[:len(pcm) - first] = pcm[first:]
        self._head = (self._head + len(pcm)) % cap
        self._n = min(cap, self._n + len(pcm))
        pcm[:] = 0

    def buffered_seconds(self) -> float:
        return self._n / self._rate if self._rate else 0.0

    def snapshot(self) -> None:
        """Copy what was heard so far aside and empty the live buffer: the next attempt hears only new audio."""
        start = (self._head - self._n) % len(self._ring) if self._n else 0
        self._snap = np.concatenate([self._ring[start:start + self._n], self._ring[:max(0, start + self._n - len(self._ring))]])
        self._ring[:] = 0
        self._n = self._head = 0

    def take(self) -> tuple[np.ndarray, int] | None:
        """The snapshot and its rate, no longer held here. The caller zeroes it when done."""
        snap, self._snap = self._snap, None
        return None if snap is None or not len(snap) else (snap, self._rate)

    def clear(self) -> None:
        self._ring[:] = 0
        if self._snap is not None:
            self._snap[:] = 0
        self._n = self._head = 0
        self._snap = None


@dataclass
class StepResult:
    status: Literal["ok", "failed", "skipped", "left", "person"]
    keypad: bool = False


class _Step(AgentTask[StepResult]):
    """What both steps share: no model, no early reply, one fixed line per outcome, a result that is never speech."""

    def __init__(self, deps: "CallDeps", turn_handling: dict, what: str):
        super().__init__(instructions=f"{what} by code. No model reply.", tools=[], llm=None, turn_handling=turn_handling)
        self._deps, self._misses = deps, 0
        self._parts: list[str] = []  # the caller's finals this turn, cut out of the stream
        self._closing, self._last_final = False, 0.0
        self._posts: set[asyncio.Task] = set()

    def _take(self, text: str) -> None:
        self._last_final = asyncio.get_running_loop().time()
        if not self._closing:
            self._parts.append(text)
        # the words never reach the agent's hook, so the guard reads them here; only the class enum is posted
        if (r := screen(" ".join(self._parts[-2:]) if not self._closing else text)).flagged:
            t = asyncio.create_task(self._deps.client.guard_flag(r.kind, r.reasons))
            self._posts.add(t)
            t.add_done_callback(self._posts.discard)

    def _cleanup(self) -> None:
        pass

    def complete(self, result) -> None:
        self._cleanup()
        super().complete(result)

    async def on_exit(self) -> None:
        self._cleanup()

    async def _end(self, status: str, line: str | None, *, keypad: bool = False) -> None:
        """Say the line (None: the caller of the step speaks next), then hold the floor until playout is done and the caller
        has been quiet for QUIET seconds (at most HOLD), so a trailing segment of the answer is dropped here."""
        if self.done() or self._closing:
            return
        self._closing = True
        self._parts.clear()
        loop = asyncio.get_running_loop()
        try:
            if line:
                await self.session.say(line).wait_for_playout()
        except Exception as e:
            log.warning("verification line failed: %s", type(e).__name__)
        end = self._last_final = max(self._last_final, loop.time())
        while loop.time() - self._last_final < QUIET and loop.time() - end < HOLD:
            await asyncio.sleep(0.1)
        if not self.done():
            self.complete(StepResult(status, keypad=keypad))

    async def _miss(self, again: str, failed: str, *, keypad: bool = False) -> None:
        """An unparseable answer: ask again, a bounded number of times."""
        self._misses += 1
        if self._misses < MAX_MISSES:
            self.session.say(again)
        else:
            await self._end("failed", failed, keypad=keypad)

    async def _guarded(self, turn, down: str) -> None:
        """Run one turn. Any failure fails the step with the systems line; the model never runs."""
        if self.done() or self._closing or getattr(self._deps, "fault", None) is not None:
            raise StopResponse()
        try:
            await turn()
        except Exception as e:  # the type only: the exception could carry a probe or a date
            log.warning("verification step failed: %s", type(e).__name__)
            await self._end("failed", down)
        raise StopResponse()


class _VoiceStep(_Step):
    """A step that also captures the caller's audio while _tap is on; every way out stops the tap and clears the capture."""
    placeholder = PLACEHOLDER

    def __init__(self, deps: "CallDeps", turn_handling: dict, what: str):
        super().__init__(deps, turn_handling, what)
        self._cap, self._tap, self._sid = VoiceCapture(), False, None

    def _cleanup(self) -> None:
        self._tap = False
        self._cap.clear()

    def stt_node(self, audio, model_settings):
        async def tapped():
            try:
                async for frame in audio:
                    if self._tap:
                        self._cap.feed(frame)
                    yield frame
            finally:
                self._cleanup()
        return divert_secret(Agent.default.stt_node(self, tapped(), model_settings), self._take, self.placeholder)


class CallerVoiceTask(_VoiceStep):
    placeholder = lines.ID_PLACEHOLDER

    def __init__(self, deps: "CallDeps"):
        super().__init__(deps, {**_NO_REPLY, "endpointing": {"max_delay": ANSWER_MAX_DELAY}}, "Verify the caller's voice")

    async def on_enter(self) -> None:
        if self._deps.embedder is None:
            return await self._end("failed", lines.VOICE_FAILED, keypad=True)
        self._tap, self._sid = True, self._caller_sid()
        self.session.say(lines.ASK_CUSTOMER_ID)

    @turn_hook
    async def on_user_turn_completed(self, turn_ctx, new_message) -> None:
        await self._guarded(self._turn, lines.SYSTEMS_DOWN)

    def _caller_sid(self) -> str | None:
        sid = getattr(self._deps.client, "caller_sid", None)
        return sid if isinstance(sid, str) else None

    def _rejoined(self) -> bool:
        return self._caller_sid() != self._sid

    async def _turn(self) -> None:
        text, self._parts = " ".join(self._parts), []
        if self._rejoined():
            self._cap.clear()
            return await self._end("failed", lines.VOICE_FAILED, keypad=True)
        self._cap.snapshot()
        cid = parse_customer_id(text)
        gone = leaving(text) if cid is None else None
        del text
        taken = self._cap.take()
        if gone:
            if taken is not None:
                taken[0][:] = 0
            return await self._end(gone, None)
        if cid is None or taken is None:
            return await self._miss(lines.REASK_ID, lines.VOICE_FAILED, keypad=True)
        try:
            vec = await asyncio.to_thread(self._deps.embedder.embed_utterance, *taken)
        finally:
            taken[0][:] = 0
        if vec is None:
            return await self._miss(lines.REASK_ID, lines.VOICE_FAILED, keypad=True)
        if self._rejoined():
            return await self._end("failed", lines.VOICE_FAILED, keypad=True)
        r = await asyncio.wait_for(self._deps.client.voice_verify(cid, vec.tolist()), CHECK_WAIT)
        if r.get("verified"):
            await self._end("ok", lines.voice_ok())
        elif r.get("attempts_left", 0) > 0:
            self.session.say(lines.VOICE_RETRY)
        else:
            await self._end("failed", lines.VOICE_FAILED, keypad=True)


class EnrolCaptureTask(_VoiceStep):
    """After a spoken yes: ENROL_CLIPS turns of at least ENROL_MIN_SECONDS each, embedded in memory. Everything the
    caller says here is cut out of the stream. `clips` holds the vectors; the audio is zeroed after each embedding."""

    def __init__(self, deps: "CallDeps"):
        super().__init__(deps, _NO_REPLY, "Capture the caller's voice")
        self.clips = []

    async def on_enter(self) -> None:
        if self._deps.embedder is None:
            return await self._end("failed", lines.ENROL_FAILED)
        sid = getattr(self._deps.client, "caller_sid", None)
        self._tap, self._sid = True, sid if isinstance(sid, str) else None
        self.session.say(lines.ENROL_SPEAK)

    @turn_hook
    async def on_user_turn_completed(self, turn_ctx, new_message) -> None:
        await self._guarded(self._turn, lines.ENROL_FAILED)

    async def _turn(self) -> None:
        self._parts = []
        sid = getattr(self._deps.client, "caller_sid", None)
        if (sid if isinstance(sid, str) else None) != self._sid:
            self._cap.clear()
            return await self._end("failed", lines.ENROL_FAILED)
        self._cap.snapshot()
        taken = self._cap.take()
        long_enough = taken is not None and len(trim_silence(to_16k_mono(*taken))) >= ENROL_MIN_SECONDS * 16000
        if not long_enough:
            if taken is not None:
                taken[0][:] = 0
            return await self._miss(lines.ENROL_MORE, lines.ENROL_FAILED)
        try:
            vec = await asyncio.to_thread(self._deps.embedder.embed_utterance, *taken)
        finally:
            taken[0][:] = 0
        if vec is None:
            return await self._miss(lines.ENROL_MORE, lines.ENROL_FAILED)
        self.clips.append(vec.tolist())
        if len(self.clips) >= ENROL_CLIPS:
            await self._end("ok", lines.ENROL_CAPTURED)
        else:
            self.session.say(lines.ENROL_NEXT)


async def offer_enrolment(deps: "CallDeps", session, *, tier: str | None = None) -> None:
    """Once per call, only with SYNAPSE_VOICE_ENROL=1, only on the voice channel, only for a strong_verified caller who has no
    voiceprint: ask in words; only a spoken yes (decided by code) captures anything. Any failure says a fixed line and the
    call goes on; nothing here logs audio, a vector or the caller's words."""
    if os.environ.get("SYNAPSE_VOICE_ENROL") != "1" or deps.embedder is None or deps.channel != "voice" or deps.enrol_offered:
        return
    deps.enrol_offered = True
    from synapse.workers.common import answer
    from synapse.workers.confirm import ConfirmedAction
    try:
        rec = await deps.client.get_record()
        if not tiers.tier_ok(rec["tier"], "voice.enrol") or rec.get("voice_enrolled") is not False or rec.get("voice_status") == "opted_out":
            return

        async def nothing() -> dict:
            return {}
        outcome = await ConfirmedAction(lines.ENROL_ASK, nothing, nothing, decide=lambda t: answer(t, "", ""), ask_again=lines.ENROL_ASK_AGAIN)
        if outcome.result is None:
            if outcome.decided:  # an unclear answer or a timeout is not a no: the caller is asked again next call
                await deps.client.voice_enrol(False, [])
            return
        task = EnrolCaptureTask(deps)
        r = await task
        clips, task.clips = task.clips, []
        if r.status != "ok" or len(clips) < ENROL_CLIPS:
            session.say(lines.ENROL_FAILED)
            return
        stored = await deps.client.voice_enrol(True, clips)
        session.say(lines.ENROL_OK if stored.get("enrolled") is True else lines.ENROL_FAILED)
    except Exception as e:
        log.warning("enrolment failed: %s", type(e).__name__)
        try:
            session.say(lines.ENROL_FAILED)
        except Exception as e2:
            log.warning("enrolment failed line not spoken: %s", type(e2).__name__)


class DateOfBirthTask(_Step):
    def __init__(self, deps: "CallDeps"):
        # "vad": a pause ends the turn and _carry joins the date back up
        super().__init__(deps, {"turn_detection": "vad", **_NO_REPLY}, "Confirm the caller's date of birth")
        self._carry = ""  # the last turn's text when it did not parse

    def _cleanup(self) -> None:
        self._parts.clear()
        self._carry = ""

    def stt_node(self, audio, model_settings):
        return divert_secret(Agent.default.stt_node(self, audio, model_settings), self._take)

    async def on_enter(self) -> None:
        try:
            rec = await self._deps.client.get_record()
            tier = rec["tier"]
        except Exception as e:
            log.warning("verification step failed: %s", type(e).__name__)
            return await self._end("failed", lines.SYSTEMS_DOWN)
        if tiers.tier_ok(tier, "verify", "strong_verified") or not tiers.meets_tier(tier, "voice_verified"):
            self.complete(StepResult("skipped"))
        elif rec.get("dob_locked"):
            await self._end("failed", lines.DOB_FAILED)
        else:
            self.session.say(lines.ASK_DOB)

    @turn_hook
    async def on_user_turn_completed(self, turn_ctx, new_message) -> None:
        await self._guarded(self._turn, lines.SYSTEMS_DOWN)

    async def _turn(self) -> None:
        text, self._parts = " ".join(self._parts), []
        d = parse_spoken_dob(f"{self._carry} {text}") or parse_spoken_dob(text)
        self._carry = "" if d else text
        gone = leaving(text) if d is None else None
        del text
        if gone:
            return await self._end(gone, None)
        if d is None:
            return await self._miss(lines.DOB_REASK, lines.DOB_FAILED)
        r = await asyncio.wait_for(self._deps.client.verify_dob(d.isoformat()), CHECK_WAIT)
        if r.get("verified"):
            await self._end("ok", lines.DOB_OK)
        elif "refused" not in r and r.get("attempts_left", 0) > 0:
            self.session.say(lines.DOB_RETRY)
        else:
            await self._end("failed", lines.DOB_FAILED)


def build_verification(deps: "CallDeps", *, strong: bool, voice: bool = True) -> TaskGroup:
    """The steps in order. summarize_chat_ctx=False: no model call over the group's context. voice=False when the
    caller already matched by voice."""
    group = TaskGroup(summarize_chat_ctx=False)
    if voice:
        group.add(lambda: CallerVoiceTask(deps), id="voice", description="Verify the caller by voice")
    if strong:
        group.add(lambda: DateOfBirthTask(deps), id="dob", description="Confirm the caller's date of birth")
    return group


JOIN_WAIT = env_setting("CALLER_JOIN_TIMEOUT", "60", float, 10, 600)  # seconds a chat+voice call waits for the voice leg's caller
JOIN_POLL, JOIN_POLL_MAX = 0.25, 1.0  # first pause, then doubling to 1 s: each read writes one call-state audit row


def _not_joined(e: Exception) -> bool:
    """call-state's 409 for a chat+voice call whose voice-leg caller has not joined yet."""
    r = getattr(e, "response", None)
    try:
        return r is not None and r.status_code == 409 and r.json().get("detail") == "caller not joined"
    except (ValueError, AttributeError):
        return False


async def run_verification(deps: "CallDeps", level: Literal["voice", "strong"]) -> str:
    """Run the steps the caller still needs, then report the tier call-state holds."""
    need = "strong_verified" if level == "strong" else "voice_verified"

    loop = asyncio.get_running_loop()
    joined_by: float | None = None  # set at the first "caller not joined"

    async def tier() -> str | None:
        nonlocal joined_by
        pause = JOIN_POLL
        while True:
            try:
                return (await deps.client.get_record())["tier"]
            except Exception as e:
                # chat+voice: until the caller joins call-state refuses the read (409): wait for the join, bounded
                if deps.channel == "chat+voice" and _not_joined(e) and not deps.ended.is_set():
                    joined_by = joined_by if joined_by is not None else loop.time() + JOIN_WAIT
                    if loop.time() < joined_by:
                        try:
                            await asyncio.wait_for(deps.ended.wait(), min(pause, joined_by - loop.time()))
                        except TimeoutError:
                            pass
                        pause = min(pause * 2, JOIN_POLL_MAX)
                        continue
                log.warning("could not read the call record: %s", type(e).__name__)
                return None

    have = await tier()
    steps: dict = {}
    if have is not None and not tiers.tier_ok(have, "verify", need):
        try:
            if deps.chat_gate is not None:
                await deps.chat_gate.run()
                if deps.chat_gate is None:
                    have = await tier()
            if deps.chat_gate is None and have is not None and not tiers.tier_ok(have, "verify", need):
                steps = (await build_verification(deps, strong=level == "strong",
                                                  voice=not tiers.meets_tier(have, "voice_verified"))).task_results
        except Exception as e:
            log.warning("verification group failed: %s", type(e).__name__)
        have = await tier()
    from synapse.workers.base import expect_input
    gave_up = next((r.status for r in steps.values() if getattr(r, "status", None) in ("left", "person")), None)
    if gave_up and not (have is not None and tiers.tier_ok(have, "verify", need)):
        await expect_input(deps, "")
        return _PERSON if gave_up == "person" else _LEFT
    if have is not None and tiers.tier_ok(have, "verify", need):
        if deps.chat_gate is None:
            await expect_input(deps, "")
        return f"verified: {have}"
    if deps.chat_gate is not None:
        return _NOT_VERIFIED
    if deps.ended.is_set():
        return _NOT_VERIFIED_VOICE
    deps.expect_need = need
    await expect_input(deps, "")  # a re-ask toggles the attribute so the page opens the pad again
    await expect_input(deps, "pin")
    return _KEYPAD_TOLD if getattr(steps.get("voice"), "keypad", False) else _NOT_VERIFIED_VOICE
