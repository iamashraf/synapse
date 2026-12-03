"""The end_call tool: the caller is done. The model decides that, as it decides a transfer. The first call asks once for
brief feedback; the next call (after the caller answers or declines) says goodbye and ends the call. Code speaks both
lines. A caller silent after the ask gets the goodbye from away.py. The goodbye plays in full, the session closes, and
agent.py then ends the job and deletes the room, so the caller's page shows the end. The spoken answer is kept in the
call's transcript only; nothing else stores it.

Off unless SYNAPSE_CLOSING_FEEDBACK=1: the tool is model input, so it changes what the registry's recorded token counts
describe and what the evals graded. Off, every agent is built exactly as before."""
import os

from livekit.agents import AgentTask, RunContext, StopResponse, function_tool

from synapse.workers import lines


def enabled() -> bool:
    return os.environ.get("SYNAPSE_CLOSING_FEEDBACK") == "1"

DESCRIPTION = ("Call this when the caller says they have nothing more and want to finish the call. The first call asks "
               "the caller for brief feedback; the system speaks it. After they answer or decline, call it again: the "
               "system says goodbye and ends the call. If they raise a new request instead, help them and do not call it. "
               "Say nothing yourself when you call it.")
REFUSED = "The call cannot end now. Nothing was said. Carry on helping the caller."


def can_close(deps, session) -> bool:
    """Only a voice call the assistant holds: not a chat, not while a person has the call, is on it or is waited for,
    not while the keypad is open, and not inside a confirmation or verification (an AgentTask)."""
    return (deps.channel == "voice" and deps.mode == "active" and not deps.expecting
            and not (deps.staff is not None and deps.staff.live) and not isinstance(session.current_agent, AgentTask))


def say_goodbye(session, deps) -> None:
    """The goodbye, uninterruptible so it plays in full; drain closes the session after it. Once only."""
    if deps.closing == "done":
        return
    deps.closing = "done"  # agent.py reads it when the session closes: end the job and delete the room
    session.say(lines.GOODBYE, allow_interruptions=False)
    session.shutdown(drain=True)


def make_end_call_tool():
    @function_tool(name="end_call", description=DESCRIPTION)
    async def end_call(context: RunContext) -> str:
        deps, session = context.userdata, context.session
        if not can_close(deps, session):
            return REFUSED
        agent = session.current_agent
        if agent._claim == "end" or not agent._claim_turn("end"):  # a second call this turn, or a transfer or action holds it
            raise StopResponse()
        if deps.closing:  # asked already: the answer, a refusal, or a second "I'm done"
            say_goodbye(session, deps)
        else:
            deps.closing = "asked"
            session.say(lines.FEEDBACK_ASK)
        raise StopResponse()
    return end_call
