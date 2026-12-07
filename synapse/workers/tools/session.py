"""How far the caller has verified."""
import logging

from livekit.agents import RunContext, StopResponse, function_tool
from livekit.agents.llm import ToolResult

from synapse.workers.ability import Made
from synapse.workers.base import timed_tool
from synapse.workers.verify import offer_enrolment

log = logging.getLogger(__name__)


@function_tool
@timed_tool
async def check_verification(host, context: RunContext) -> str | ToolResult:
    """Check how far the caller has verified. Returns only unverified, voice_verified or strong_verified."""
    try:
        async with host.checking(context):
            tier = (await host.session.userdata.client.get_record())["tier"]
    except Exception as e:
        log.warning("call %s: check_verification: tier unreadable: %s", getattr(host.session.userdata, "call_id", "?"), type(e).__name__)
        host.session.say(host.session.userdata.lines.BANK_DOWN)
        raise StopResponse()
    if tier == "strong_verified":
        await offer_enrolment(host.session.userdata, host.session)
    return tier


def make_check_verification(host) -> Made:
    return Made(check_verification.__get__(host, type(host)))
