"""The front-door agent: routes the caller to a team. It has no bank tools."""
from typing import Literal

from livekit.agents import RunContext, function_tool

from synapse.workers.base import CallDeps, SynapseAgent, timed_tool
from synapse.workers.verify import run_verification


class FrontDoor(SynapseAgent):
    label = "front_door"

    @function_tool
    @timed_tool
    async def check_verification(self) -> str:
        """Check how far the caller has verified. Returns only unverified, voice_verified or strong_verified."""
        try:
            return (await self.session.userdata.client.get_record())["tier"]
        except Exception:
            return "Cannot check right now."

    @function_tool
    @timed_tool
    async def verify_caller(self, context: RunContext[CallDeps], level: Literal["voice", "strong"]) -> str:
        """Verify the caller. Call it when a transfer was refused because the caller must verify first. Use level voice
        for card services. Use strong only when the transfer says it needs it or the caller asks for the extra
        date-of-birth check.

        Args:
            level: voice, or strong for voice plus date of birth
        """
        return await run_verification(context.userdata, level)
