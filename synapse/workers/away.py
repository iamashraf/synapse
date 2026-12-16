"""The idle caller. The first `user_state_changed` "away" gets STILL_THERE, the second LAPSE and the end of the call;
caller speech starts the count again. Right after the feedback question the first away gets the goodbye instead. With an
offer of a person unanswered, the second away asks it again and the third queues the caller for a person instead.
Expected silence says nothing: a chat, a person on the call or being waited for, keypad entry, a confirmation or
verification step, and a fault handoff that is running or waiting. Nor does silence while the caller's last words are
still being transcribed: their turn is coming (at most TRANSCRIBING_S after they stopped speaking)."""
import asyncio
import logging

from livekit.agents import AgentTask

from synapse.errlog import task_failed
from synapse.workers import lines
from synapse.workers.closing import end, say_goodbye
from synapse.workers.human import fault_pending

log = logging.getLogger(__name__)
TRANSCRIBING_S = 30.0  # the longest wait for a transcript that still holds the silence count (14-21 s seen under load)


def watch_away(session, deps, staff=None, in_room=lambda: True) -> None:
    """in_room: whether the caller is in the room now. A chat+voice caller who is not types on the chat page."""
    count, closing = 0, None
    heard, stopped = False, None  # a final transcript since the caller began speaking; when they stopped without one

    def quiet() -> bool:
        return (deps.channel == "chat" or (deps.channel == "chat+voice" and not in_room()) or deps.mode != "active" or bool(deps.expecting) or (staff is not None and staff.live)
                or isinstance(session.current_agent, AgentTask) or fault_pending(deps))

    def transcribing() -> bool:
        return stopped is not None and asyncio.get_running_loop().time() - stopped < TRANSCRIBING_S

    @session.on("user_input_transcribed")
    def _(ev):
        nonlocal heard, stopped
        if ev.is_final:
            heard, stopped = True, None

    @session.on("user_state_changed")
    def _(ev):
        nonlocal count, closing, heard, stopped
        if ev.new_state == "speaking":
            count, heard, stopped = 0, False, None
        elif ev.old_state == "speaking" and not heard:
            stopped = asyncio.get_running_loop().time()
        if ev.new_state != "away":
            return
        if quiet() or transcribing():
            count = 0
            session.reset_away_timer()
            return
        count += 1
        if deps.closing == "asked":
            say_goodbye(session, deps)
        elif count == 1:
            session.reset_away_timer()
            session.say(lines.STILL_THERE)
        elif closing is None or closing.done():  # a close still running is not started twice
            closing = asyncio.create_task(_close(session, deps))  # held: the loop keeps only a weak reference
            closing.add_done_callback(task_failed("away close"))


async def _close(session, deps) -> None:
    """A flow call ends on its step's timeout edge, unless an offer of a person is unanswered (DirectEngine._unanswered).
    Without a flow, or when call-state refuses, the worker says LAPSE and closes itself."""
    if (engine := deps.engine) is not None:
        try:
            if (await engine.deliver("timeout", away=True)).type == "end":
                return
            if engine.offer_held:  # asked again about a person (or queued for one): the next silence counts again
                session.reset_away_timer()
                return
        except Exception as e:
            log.warning("call %s: away not delivered: %s", deps.call_id, type(e).__name__)
    end(session, "lapse", lines.LAPSE)
