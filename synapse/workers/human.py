"""The request_human tool: queues the caller for a person. Code speaks every line; the model says nothing more that turn."""
import asyncio
import logging
from typing import Literal

from livekit import rtc
from livekit.agents import RunContext, StopResponse, function_tool

from synapse.livekit_grants import AGENT_PREFIX

from .closing import note_end
from .escalation_lines import DEAD_ENDS, NO_COLLEAGUE, UNAVAILABLE, escalation_line
from .waiting import MODES, set_mode

log = logging.getLogger(__name__)
sleep = asyncio.sleep  # a name of this module, so a test can run the fault retries on a fake clock
FAULT_TRIES = 3  # escalation attempts after a fault, the first included; then the caller is told and the call stays open
FAULT_PAUSE = 5.0  # seconds before the second attempt; each later pause doubles


def staff_audio_identity(p) -> str | None:
    """A participant counts only with a staff identity (agent-human-*, minted by call-state alone) and a published audio track."""
    if p.identity.startswith(AGENT_PREFIX) and any(t.kind == rtc.TrackKind.KIND_AUDIO for t in p.track_publications.values()):
        return p.identity


class StaffOnCall:
    """Whether a staff voice is in the room. The assistant says nothing more once one is: lines it already started or
    queued are cut off, and a directive line arriving later (the "accepted" line can trail the join) is dropped."""
    def __init__(self, timer=asyncio.wait_for):
        self._who: set[str] = set()  # identities of the staff voices in the room; the timer is injectable for tests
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


async def relay_staff_media(client, identity: str, event: str, tries: int = 4, pause: float = 1.0) -> None:
    """Tell call-state (the repeat is a no-op there); a refusal (4xx) is final, anything else is retried a few times."""
    for i in range(tries):
        try:
            await client.staff_media(identity, event)
            return
        except Exception as e:
            code = getattr(getattr(e, "response", None), "status_code", 500)
            if 400 <= code < 500 or i == tries - 1:
                log.warning("staff media relay (%s) not accepted: %s", event, type(e).__name__)
                return
            await asyncio.sleep(pause)

DESCRIPTION = ("Call this when the caller asks to speak to a person, a human, an agent, a manager or the team, or when you "
               "cannot help them. It queues them for a member of staff. Do not promise anything yourself; the system "
               "speaks the next line.")


def human_only(agent) -> bool:
    """The step's only way forward is a person: no tools, and `handoff_human` is its one handoff edge."""
    step = getattr(agent, "_step", None)
    return step is not None and not step.tools and {e for e in step.on if e.startswith("handoff_")} == {"handoff_human"}


async def end_call_no_colleague(deps, session) -> bool:
    """No person can take this call and the agent has nothing else to offer: say the fixed line and end through the step's
    own `max_turns` edge (its `bye` end step; `timeout` is refused until the clock is due). False (nothing said) for any other step: that agent carries on, as before.
    A call handed over after a fault never ends here: the caller is told and the request is tried again (fault_again)."""
    if getattr(deps, "fault", None) is not None:
        return fault_again(deps, session)
    engine = getattr(deps, "engine", None)
    if engine is None or not human_only(session.current_agent):
        return False
    session.say(NO_COLLEAGUE, allow_interruptions=False)  # the call's last line: heard in full
    note_end(deps, "no_colleague")  # the bye step's end says why, not the max_turns edge's turn_limit
    try:
        d = await deps.client.get_flow()  # the escalation that just lapsed may have left call-state on its escalate step
        if "refused" not in d:
            await engine.observed(d)
        await engine.deliver("max_turns", said=True)
    except Exception as e:  # the type only: the line is said; the step's own clock ends the call in the end
        deps.end_hint = ""  # that later end gives its own reason
        log.warning("could not end the call after no colleague: %s", type(e).__name__)
    return True


def speak_answer(deps, session, answer, only=False) -> bool:
    """Say call-state's escalation answer: its directive lines, then follow its mode. True when nobody can come and `only` says to end."""
    pump = getattr(deps, "pump", None)
    gone = False
    for d in answer.get("directives") or []:
        if pump is not None and d["seq"] <= pump.after:  # the pump's own poll already said it
            continue
        line = escalation_line(d["key"], d.get("display_name"))
        if line and only and d["key"] in DEAD_ENDS:
            gone = True  # nobody can come: the goodbye replaces "I'll keep helping you myself"
        elif line:
            session.say(line)
        if pump is not None:
            pump.consumed(d["seq"])
    if answer.get("mode") in MODES:
        set_mode(deps, answer["mode"])
        if pump is not None:
            pump.mode = answer["mode"]  # the pump's fail-safe is keyed on its own mode
    return gone


async def hand_to_person(deps, session, reason: str) -> bool:
    """Code, not the model, queues the caller for a person when a long call outgrew its context (compaction.py) and says
    call-state's lines. False, with nothing said, when no person is coming: the caller decides what is said then."""
    try:
        return not speak_answer(deps, session, await deps.client.escalate("context_limit", reason, None), only=True)
    except Exception as e:  # the type only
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
        # own claim kind, so a transfer in the same turn (either order) is refused, and so is a second request
        if agent._claim == "human" or not agent._claim_turn("human"):
            raise StopResponse()
        await ask_for_person(deps, session, reason)
        raise StopResponse()
    return request_human


async def ask_for_person(deps, session, reason: str) -> None:
    """Queue the caller for a person and say call-state's lines (request_human, and a caller who asks for one instead of
    verifying: front_door.py). Code speaks every line."""
    only = human_only(session.current_agent) and getattr(deps, "engine", None) is not None
    def apply(answer):
        return speak_answer(deps, session, answer, only)
    gone = False
    try:
        gone = apply(await deps.client.escalate("caller_request", reason, None))
    except Exception as e:
        code = getattr(getattr(e, "response", None), "status_code", 500)
        log.warning("request_human failed: %s %s", type(e).__name__, code)
        # a timeout may have come after call-state queued the caller: ask it, so the caller is not told "I'll keep helping
        # you myself" and then "queued". A flow edge to a person with the flag off lands here too (no route): UNAVAILABLE.
        try:
            after = deps.pump.after if getattr(deps, "pump", None) is not None else 0
            answer = await deps.client.directives(after, 0)
            queued = answer.get("mode") == "waiting"
        except Exception:
            answer, queued = None, False
        if queued:
            gone = apply(answer)
        elif only and not 400 <= code < 500:  # call-state unreachable on a person-only step: a fault, never an end (owner rule)
            start_fault_handoff(deps, session)
        elif not await end_call_no_colleague(deps, session):
            session.say(UNAVAILABLE)
    if gone:
        await end_call_no_colleague(deps, session)


class FaultHandoff:
    """deps.fault: the assistant handed the call to a person after a fault. The attempts so far and the one running or waiting."""
    def __init__(self):
        self.tries, self.retry, self.told = 0, None, False


def start_fault_handoff(deps, session, *, said: bool = False) -> None:
    """A fault the assistant cannot carry on through (a broken flow, the model or speech failing, a resume that cannot read
    the record): the call goes to a person and is never ended for it. Once per call. The assistant stops acting first: the
    flow engine halts, and the turn gate (waiting.gate) and the model node (base.py) drop everything from now on. Then the
    fixed line (unless `said`: the caller already heard it) and the existing escalation, trigger ai_flag and reason
    cannot_help. Nothing here sets an end reason."""
    if getattr(deps, "fault", None) is not None:
        return
    deps.fault = fault = FaultHandoff()
    if (engine := getattr(deps, "engine", None)) is not None:
        engine.halt()
    if not said:
        session.say(deps.lines.FAULT_HANDOFF, allow_interruptions=False)
    fault.retry = asyncio.create_task(_fault_attempt(deps, session))  # held: the loop keeps only a weak reference


async def _fault_attempt(deps, session) -> None:
    fault = deps.fault
    fault.tries += 1
    try:
        answer = await deps.client.escalate("ai_flag", "cannot_help", None)
    except Exception as e:  # the type only
        code = getattr(getattr(e, "response", None), "status_code", 500)
        log.warning("call %s: fault handoff attempt %d failed: %s %s", deps.call_id, fault.tries, type(e).__name__, code)
        if 400 <= code < 500:  # call-state refused (no route with the humans flag off): another try gets the same answer
            fault.tries = FAULT_TRIES
        fault.retry = None
        fault_again(deps, session)
        return
    fault.retry = None
    if answer.get("eid") is None:  # the escalation cap (ADR 0097): never asked around
        fault.tries = FAULT_TRIES
    if speak_answer(deps, session, answer, only=True) or answer.get("eid") is None:  # nobody is coming: never "I'll keep helping"
        fault_again(deps, session)


async def _fault_later(deps, session, pause: float) -> None:
    await sleep(pause)
    if not deps.ended.is_set():
        await _fault_attempt(deps, session)


def fault_again(deps, session) -> bool:
    """No person is coming to a faulted call yet (nobody free, call-state unreachable, a transfer that failed): say so and
    try again after a pause, FAULT_TRIES attempts in all, then say the last line. The call stays open either way. True: the
    caller was told, or is about to be (an attempt is already running or waiting), so the pump says nothing more."""
    fault = deps.fault
    if fault.retry is not None and not fault.retry.done():
        return True
    if fault.tries >= FAULT_TRIES:
        if not fault.told:
            fault.told = True
            session.say(deps.lines.FAULT_GAVE_UP)
        return True
    session.say(deps.lines.FAULT_RETRY)
    fault.retry = asyncio.create_task(_fault_later(deps, session, FAULT_PAUSE * 2 ** (fault.tries - 1)))
    return True
