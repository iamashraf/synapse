"""The idle caller. The library raises `user_state_changed` "away" after SPEECH_AWAY_TIMEOUT seconds with neither side
speaking, and holds its timer while one of the current agent's tools runs. The first away gets STILL_THERE, the second
LAPSE and the end of the call; caller speech starts the count again. Right after the feedback question (closing.py)
the first away gets the goodbye instead. Silence that is expected says nothing: a chat, a
person on the call or one being waited for, keypad entry, a confirmation or verification step (an AgentTask, whose
parent's tool no longer holds the timer: agent_session.py:2124-2128), and a fault handoff's attempt to reach a person
that is running or waiting (human.py). Once the attempts are spent the silence time-out applies again: it is not an error."""
import asyncio
import logging

from livekit.agents import AgentTask

from synapse.errlog import task_failed
from synapse.workers import lines
from synapse.workers.closing import end, say_goodbye
from synapse.workers.human import fault_pending

log = logging.getLogger(__name__)


def watch_away(session, deps, staff=None) -> None:
    count, closing = 0, None

    def quiet() -> bool:
        return (deps.channel == "chat" or deps.mode != "active" or bool(deps.expecting) or (staff is not None and staff.live)
                or isinstance(session.current_agent, AgentTask) or fault_pending(deps))

    @session.on("user_state_changed")
    def _(ev):
        nonlocal count, closing
        if ev.new_state == "speaking":
            count = 0
        if ev.new_state != "away":
            return
        if quiet():
            count = 0  # back to active later: a silent caller is asked again before the call ends
            session.reset_away_timer()  # away only re-arms from listening (agent_session.py:2326): watch the next silence too
            return
        count += 1
        if deps.closing == "asked":  # silent after the feedback question (closing.py): that is the answer, so the goodbye
            say_goodbye(session, deps)
        elif count == 1:
            session.reset_away_timer()
            session.say(lines.STILL_THERE)
        else:
            closing = asyncio.create_task(_close(session, deps))  # held: the loop keeps only a weak reference
            closing.add_done_callback(task_failed("away close"))


async def _close(session, deps) -> None:
    """A flow call ends on its step's timeout edge (call-state audits why; the engine says LAPSE and the end step closes).
    Without a flow, or when call-state refuses, the worker says LAPSE and closes itself."""
    if (engine := deps.engine) is not None:
        try:
            if (await engine.deliver("timeout", away=True)).type == "end":
                return
        except Exception as e:  # the type only
            log.warning("call %s: away not delivered: %s", deps.call_id, type(e).__name__)
    end(session, "lapse", lines.LAPSE)
