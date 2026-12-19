"""The request_human tool: queues the caller for a person. Code speaks every line; the model says nothing more that turn."""
import asyncio
import functools
import logging
import time
from dataclasses import dataclass
from typing import Literal

from livekit import rtc
from livekit.agents import RunContext, StopResponse, function_tool
from livekit.agents import stt as stt_lib

from synapse import otel
from synapse.errlog import task_failed
from synapse.livekit_grants import AGENT_PREFIX
from synapse.tracing import emit_span

from .closing import end, note_end, person_has_call
from .escalation_lines import DEAD_ENDS, UNAVAILABLE, escalation_line
from .waiting import MODES, set_mode

log = logging.getLogger(__name__)
sleep = asyncio.sleep
FAULT_TRIES = 3  # escalation attempts after a fault, the first included
FAULT_PAUSE = 5.0  # seconds before the second attempt; each later pause doubles


def staff_audio_identity(p) -> str | None:
    """A participant counts only with a staff identity (agent-human-*, minted by call-state alone) and a published audio track."""
    if p.identity.startswith(AGENT_PREFIX) and any(t.kind == rtc.TrackKind.KIND_AUDIO for t in p.track_publications.values()):
        return p.identity


class StaffOnCall:
    """Whether a staff voice is in the room. The assistant says nothing more once one is: lines it started or queued are
    cut off and a directive line arriving later is dropped."""
    def __init__(self, timer=asyncio.wait_for):
        self._who: set[str] = set()
        self._handles, self._timer = [], timer
        self._left = asyncio.Event()
        self._left.set()

    @property
    def live(self) -> bool:
        return bool(self._who)

    def track(self, handle) -> None:
        self._handles = [h for h in self._handles if not h.done()] + [handle]

    def joined(self, identity: str) -> None:
        self._who.add(identity)
        self._left.clear()
        for h in self._handles:
            h.interrupt()
        self._handles = []

    def left(self, identity: str) -> None:
        self._who.discard(identity)
        if not self._who:
            self._left.set()

    async def wait_left(self, timeout: float) -> bool:
        """True once no staff voice is on the call; False if one is still there after `timeout` seconds."""
        try:
            await self._timer(self._left.wait(), timeout)
        except asyncio.TimeoutError:
            return False
        return True


def status_of(e: Exception) -> int:
    """An HTTP error's status; anything else (a transport error, a timeout) counts as 500, the retryable kind."""
    return getattr(getattr(e, "response", None), "status_code", 500)


async def queued_now(deps) -> dict | None:
    """After a failed escalate: call-state's answer when it did queue the caller, else None."""
    try:
        after = deps.pump.after if getattr(deps, "pump", None) is not None else 0
        answer = await deps.client.directives(after, 0)
    except Exception as e:
        log.warning("call %s: queue state unreadable after a failed escalate: %s", getattr(deps, "call_id", "?"), type(e).__name__)
        return None
    return answer if answer.get("mode") == "waiting" else None


async def relay_staff_media(client, identity: str, event: str, tries: int = 4, pause: float = 1.0) -> None:
    """Tell call-state; a refusal (4xx) is final, anything else is retried a few times."""
    for i in range(tries):
        try:
            await client.staff_media(identity, event)
            return
        except Exception as e:
            code = status_of(e)
            if 400 <= code < 500 or i == tries - 1:
                log.warning("staff media relay (%s) not accepted: %s", event, type(e).__name__)
                return
            await sleep(pause)

async def hear_person(track, stt, vad, post, stream_of=rtc.AudioStream) -> None:
    """A person's own voice on the call as transcript lines: their audio track through the call's speech-to-text config
    and the prewarmed VAD, finals only (no partials). `post(text)` queues each one; the words never reach the model."""
    heard = stt_lib.StreamAdapter(stt=stt, vad=vad).stream()
    audio = stream_of(track)

    async def feed() -> None:
        async for ev in audio:
            heard.push_frame(ev.frame)
        heard.end_input()
    feeder = asyncio.create_task(feed())
    feeder.add_done_callback(task_failed("person audio feed"))
    try:
        async for ev in heard:
            if ev.type == stt_lib.SpeechEventType.FINAL_TRANSCRIPT and ev.alternatives and (text := ev.alternatives[0].text.strip()):
                post(text)
    finally:
        feeder.cancel()
        await audio.aclose()
        await heard.aclose()


DESCRIPTION = ("Call this when the caller asks to speak to a person, a human, an agent, a manager or the team, or when you "
               "cannot help them. It queues them for a member of staff. Do not promise anything yourself; the system "
               "speaks the next line.")


def human_only(agent) -> bool:
    """The step's only way forward is a person: no tools, and `handoff_human` is its one handoff edge."""
    step = getattr(agent, "_step", None)
    return step is not None and not step.tools and {e for e in step.on if e.startswith("handoff_")} == {"handoff_human"}


async def end_call_no_colleague(deps, session) -> bool:
    """No person can take this call and the agent has nothing else to offer: say the fixed line and end through the step's
    own `max_turns` edge. False (nothing said) for any other step. A call handed over after a fault never ends here
    (fault_again)."""
    if getattr(deps, "fault", None) is not None:
        _spend(deps)
        return fault_again(deps, session)
    engine = getattr(deps, "engine", None)
    if engine is None or not human_only(session.current_agent):
        return False
    _say(deps, session, deps.lines.NO_COLLEAGUE, allow_interruptions=False)
    note_end(deps, "no_colleague")
    try:
        d = await deps.client.get_flow()
        if "refused" not in d:
            await engine.observed(d)
        await engine.deliver("max_turns", said=True)
    except Exception as e:
        deps.end_hint = ""
        log.warning("could not end the call after no colleague: %s", type(e).__name__)
    return True


def speak_answer(deps, session, answer, only=False) -> bool:
    """Say call-state's escalation answer: its directive lines, then follow its mode. True when nobody can come and `only` says to end."""
    pump = getattr(deps, "pump", None)
    gone = False
    if answer.get("state") == "unstaffed" or any(d.get("key") in DEAD_ENDS for d in answer.get("directives") or []):
        deps.unstaffed = True
    for d in answer.get("directives") or []:
        if pump is not None and d["seq"] <= pump.after:
            continue
        line = escalation_line(d["key"])
        if line and only and d["key"] in DEAD_ENDS:
            gone = True
        elif line:
            _say(deps, session, line)
        if pump is not None:
            pump.consumed(d["seq"])
    if answer.get("mode") in MODES:
        set_mode(deps, answer["mode"])
        if pump is not None:
            pump.mode = answer["mode"]
    return gone


async def hand_to_person(deps, session, reason: str, trigger: str = "context_limit") -> bool:
    """Code, not the model, queues the caller for a person (a long call outgrew its context, a cap was reached) and says
    call-state's lines. False, with nothing said, when no person is coming."""
    try:
        return not speak_answer(deps, session, await deps.client.escalate(trigger, reason, None), only=True)
    except Exception as e:
        log.warning("hand to a person failed: %s", type(e).__name__)
        return False


def make_request_human_tool():
    @function_tool(name="request_human", description=DESCRIPTION)
    async def request_human(context: RunContext, reason: Literal["asked_for_person", "complaint", "cannot_help"]) -> None:
        """
        Args:
            reason: why the caller needs a person
        """
        deps, session = context.userdata, context.session
        agent = session.current_agent
        if agent._claim == "human" or not agent._claim_turn("human"):
            raise StopResponse()
        await ask_for_person(deps, session, reason)
        raise StopResponse()
    return request_human


async def ask_for_person(deps, session, reason: str) -> None:
    """Queue the caller for a person and say call-state's lines. Code speaks every line."""
    only = human_only(session.current_agent) and getattr(deps, "engine", None) is not None
    def apply(answer):
        return speak_answer(deps, session, answer, only)
    gone = False
    attach = getattr(getattr(session.current_agent, "grounding", None), "escalation_attachment", None)  # the caller's question, when the agent holds one
    try:
        gone = apply(await deps.client.escalate("caller_request", reason, attach() if attach else None))
    except Exception as e:
        code = status_of(e)
        log.warning("request_human failed: %s %s", type(e).__name__, code)
        # a timeout may have come after call-state queued the caller: ask it before telling the caller anything
        answer = await queued_now(deps)
        if answer is not None:
            gone = apply(answer)
        elif only and not 400 <= code < 500:  # unreachable on a person-only step: a fault, never an end
            start_fault_handoff(deps, session)
        elif not await end_call_no_colleague(deps, session):
            _say(deps, session, UNAVAILABLE)
    if gone:
        await end_call_no_colleague(deps, session)


@dataclass
class FaultHandoff:
    """deps.fault: the assistant handed the call to a person after a fault. The count of attempts is deps.fault_tries,
    kept when a person's hand-back clears the fault."""
    retry: asyncio.Task | None = None
    told: bool = False
    held: bool | None = None  # while the job starts (deps.fault_hold): the `said` of a handoff that waits for release_faults
    dropped: int = 0


def fault_line(deps) -> str:
    """The first line of a fault handoff. Without the humans flag no colleague can come: never promised."""
    return deps.lines.FAULT_HANDOFF if getattr(deps, "staff", None) is not None else deps.lines.FAULT_NO_TEAM


def start_fault_handoff(deps, session, *, said: bool = False) -> None:
    """A fault the assistant cannot carry on through: the call goes to a person and is never ended for it. Once per fault.
    The assistant stops acting first: the flow engine halts, and the turn gate, the model node and the tasks drop
    everything from now on. Then the escalation (trigger ai_flag, reason cannot_help) and fault_line (unless `said`).
    Without the humans flag nothing is queued and the call stays open. Nothing here sets an end reason."""
    if getattr(deps, "fault", None) is not None:
        return
    deps.fault = fault = FaultHandoff()
    otel.count(__name__, "synapse.call.faults", unit="{fault}")
    if (engine := getattr(deps, "engine", None)) is not None:
        engine.halt()
    if getattr(deps, "fault_hold", False):
        fault.held = said
        return
    _hand_over(deps, session, fault, said)


async def escalate_without_session(deps) -> bool:
    """The session never started: the fault handoff's escalation alone. True when the caller is queued for a person."""
    deps.fault_tries = getattr(deps, "fault_tries", 0) + 1
    try:
        answer = await deps.client.escalate("ai_flag", "cannot_help", None)
    except Exception as e:
        log.warning("call %s: fault handoff without a session failed: %s %s", deps.call_id, type(e).__name__, status_of(e))
        answer = await queued_now(deps)
    return answer is not None and answer.get("mode") == "waiting"


def release_faults(deps, session) -> None:
    """The job is up: a fault from its start is handed over now, to a person if staff exist."""
    deps.fault_hold = False
    if (fault := deps.fault) is not None and fault.held is not None:
        said, fault.held = fault.held, None
        _hand_over(deps, session, fault, said)


def _hand_over(deps, session, fault, said: bool) -> None:
    if getattr(deps, "staff", None) is not None:  # before the line: a say that fails still queues the caller
        fault.retry = asyncio.create_task(_fault_attempt(deps, session))  # held: the loop keeps only a weak reference
        fault.retry.add_done_callback(task_failed("fault handoff attempt"))
    if not said:
        _say(deps, session, fault_line(deps), allow_interruptions=False)


def _spend(deps) -> None:
    """Nobody can come: no attempt changes that, so none is made."""
    deps.fault_tries = max(getattr(deps, "fault_tries", 0), FAULT_TRIES)


async def _fault_attempt(deps, session) -> None:
    fault = deps.fault
    deps.fault_tries = getattr(deps, "fault_tries", 0) + 1
    try:
        answer = await deps.client.escalate("ai_flag", "cannot_help", None)
    except Exception as e:
        code = status_of(e)
        log.warning("call %s: fault handoff attempt %d failed: %s %s", deps.call_id, deps.fault_tries, type(e).__name__, code)
        answer = await queued_now(deps)
        if deps.fault is not fault:
            return
        if answer is None:
            fault.retry = None
            if 400 <= code < 500:
                _spend(deps)
            fault_again(deps, session)
            return
    if deps.fault is not fault:
        return
    fault.retry = None
    if speak_answer(deps, session, answer, only=True) or ("eid" in answer and answer["eid"] is None):
        _spend(deps)
        fault_again(deps, session)


async def _fault_later(deps, session, pause: float, fault) -> None:
    await sleep(pause)
    if not deps.ended.is_set() and deps.fault is fault:
        await _fault_attempt(deps, session)


def fault_again(deps, session) -> bool:
    """No person is coming to a faulted call yet. Call-state unreachable: say so and try again after a pause, FAULT_TRIES
    attempts in all. Nobody can come (spent): the last line, once. The call stays open. True: the caller was told, or is
    about to be, so the pump says nothing more."""
    fault = deps.fault
    if fault.retry is not None and not fault.retry.done():
        return True
    tries = getattr(deps, "fault_tries", 0)
    if tries >= FAULT_TRIES:
        if not fault.told:
            fault.told = True
            _say(deps, session, deps.lines.FAULT_GAVE_UP)
            if (gave_up := getattr(deps, "gave_up", None)) is not None:
                gave_up()
        return True
    _say(deps, session, deps.lines.FAULT_RETRY)
    fault.retry = asyncio.create_task(_fault_later(deps, session, FAULT_PAUSE * 2 ** max(tries - 1, 0), fault))
    fault.retry.add_done_callback(task_failed("fault handoff retry"))
    return True


def turn_hook(hook):
    """For on_user_turn_completed. An unexpected error there makes the library log it and drop the turn in silence
    (agent_activity.py:2920-2927). Instead the caller hears MODEL_TROUBLE, the error counts on the model-failure streak
    so a run of them hands the call to a person, and the turn still stops: its masking may not have run, so the model
    never sees it. StopResponse is control flow and passes through."""
    @functools.wraps(hook)
    async def guarded(self, turn_ctx, new_message):
        started = time.time()
        try:
            await hook(self, turn_ctx, new_message)
        except StopResponse:
            raise
        except Exception as e:
            _hook_failed(self.session, e)
            raise StopResponse() from None
        finally:  # the hook's own time on the turn's trace, whatever way it ends
            try:
                self.session.userdata.evidence.turns.stage("turn_hook", started, time.time())
            except (ValueError, AttributeError, RuntimeError):  # no call deps (a test's stand-in) or the session is gone
                pass
    return guarded


def _hook_failed(session, e: Exception) -> None:
    # the type only: the message may quote the caller
    log.warning("call %s: turn hook failed: %s", getattr(getattr(session, "userdata", None), "call_id", "?"), type(e).__name__)
    try:
        deps = session.userdata
        emit_span("turn.hook_error", {}, deps.call_id)
        if deps.fault is not None:  # already handed to a person: what the turn gate does on a faulted call
            fault_turn(deps, session)
            return
        deps.failures.streak += 1
        if deps.failures.streak >= session.conn_options.max_unrecoverable_errors:
            start_fault_handoff(deps, session)
        else:
            _say(deps, session, deps.lines.MODEL_TROUBLE)
    except Exception as e2:
        log.warning("turn hook failure not handled: %s", type(e2).__name__)


def fault_turn(deps, session) -> None:
    """A caller turn the turn gate dropped on a faulted call. While a person may still come nothing is said. Once nobody
    can, the first such turn hears the honest line again and the next ends the call (no_colleague)."""
    fault = deps.fault
    if fault.held is not None or fault_pending(deps) or person_has_call(deps) or (getattr(deps, "staff", None) is not None and not fault.told):
        return
    fault.dropped += 1
    if fault.dropped == 1:
        session.say(fault_line(deps) if getattr(deps, "staff", None) is None else deps.lines.FAULT_GAVE_UP, allow_interruptions=False)
    else:
        end(session, "no_colleague", deps.lines.GOODBYE)


def person_may_come(deps) -> bool:
    """A fault handoff that can still reach a person: staff exist and the attempts have not given up."""
    fault = getattr(deps, "fault", None)
    return fault is not None and getattr(deps, "staff", None) is not None and not fault.told


def _say(deps, session, text: str, **kw) -> None:
    """A fault path's line. A lost chat's caller reads it (deps.lost_chat_line); a closed session loses it and the
    attempt to reach a person goes on."""
    if (post := getattr(deps, "lost_chat_line", None)) is not None:
        post(text)
        return
    try:
        session.say(text, **kw)
    except Exception as e:
        log.warning("fault line not said: %s", type(e).__name__)


def fault_pending(deps) -> bool:
    """An attempt to reach a person is running or waiting for its pause."""
    fault = getattr(deps, "fault", None)
    return fault is not None and fault.retry is not None and not fault.retry.done()
