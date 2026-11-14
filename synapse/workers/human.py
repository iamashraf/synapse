"""The request_human tool: queues the caller for a person. Code speaks every line; the model says nothing more that turn."""
import logging
from typing import Literal

from livekit.agents import RunContext, StopResponse, function_tool

from .escalation_lines import escalation_line

log = logging.getLogger(__name__)

DESCRIPTION = ("Call this when the caller asks to speak to a person, a human, an agent, a manager or the team, or when you "
               "cannot help them. It queues them for a member of staff. Do not promise anything yourself; the system "
               "speaks the next line.")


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
        try:
            answer = await deps.client.escalate("caller_request", reason, None)
            for d in answer.get("directives", []):
                line = escalation_line(d["key"], d.get("display_name"))
                if line:
                    session.say(line)
                if getattr(deps, "pump", None) is not None:
                    deps.pump.consumed(d["seq"])
            if answer.get("mode"):
                deps.mode = answer["mode"]
                if getattr(deps, "pump", None) is not None:
                    deps.pump.mode = answer["mode"]  # the pump's fail-safe is keyed on its own mode
        except Exception as e:
            log.warning("request_human failed: %s", type(e).__name__)
            # a flow edge to a person with the flag off lands here (no route): the caller is told and the agent carries on
            session.say(escalation_line("unavailable"))
        raise StopResponse()
    return request_human
