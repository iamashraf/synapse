"""The front-door agent: routes the caller to a team. It has no bank tools."""
from livekit.agents import StopResponse, function_tool

from synapse.workers.base import SynapseAgent, timed_tool


class FrontDoor(SynapseAgent):
    label = "front_door"

    @function_tool
    @timed_tool
    async def check_verification(self) -> str:
        """Check whether the caller has verified on the keypad. Returns only verified or unverified."""
        try:
            state = (await self.session.userdata.client.get_state())["state"]
        except Exception:
            self.session.say(self.session.userdata.lines.BANK_DOWN)
            raise StopResponse()
        return "verified" if state == "verified" else "unverified"
