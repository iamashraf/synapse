"""The request_human tool: queues the caller for a person. Code speaks every line; the model says nothing more that turn."""
import logging
from typing import Literal

from livekit.agents import RunContext, StopResponse, function_tool

from .escalation_lines import DEAD_ENDS, NO_COLLEAGUE, UNAVAILABLE, escalation_line
from .waiting import MODES, set_mode

log = logging.getLogger(__name__)

DESCRIPTION = ("Call this when the caller asks to speak to a person, a human, an agent, a manager or the team, or when you "
               "cannot help them. It queues them for a member of staff. Do not promise anything yourself; the system "
               "speaks the next line.")


def human_only(agent) -> bool:
    """The step's only way forward is a person: no tools, and `handoff_human` is its one handoff edge."""
    step = getattr(agent, "_step", None)
    return step is not None and not step.tools and {e for e in step.on if e.startswith("handoff_")} == {"handoff_human"}


async def end_call_no_colleague(deps, session) -> bool:
    """No person can take this call and the agent has nothing else to offer: say the fixed line and end through the step's
    own `max_turns` edge (its `bye` end step; `timeout` is refused until the clock is due). False (nothing said) for any other step: that agent carries on, as before."""
    engine = getattr(deps, "engine", None)
    if engine is None or not human_only(session.current_agent):
        return False
    session.say(NO_COLLEAGUE)
    try:
        d = await deps.client.get_flow()  # the escalation that just lapsed may have left call-state on its escalate step
        if "refused" not in d:
            await engine.observed(d)
        await engine.deliver("max_turns", said=True)
    except Exception as e:  # the type only: the line is said; the step's own clock ends the call in the end
        log.warning("could not end the call after no colleague: %s", type(e).__name__)
    return True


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
        only = human_only(agent) and getattr(deps, "engine", None) is not None
        def apply(answer):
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
        gone = False
        try:
            gone = apply(await deps.client.escalate("caller_request", reason, None))
        except Exception as e:
            log.warning("request_human failed: %s", type(e).__name__)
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
            elif not await end_call_no_colleague(deps, session):
                session.say(UNAVAILABLE)
        if gone:
            await end_call_no_colleague(deps, session)
        raise StopResponse()
    return request_human
