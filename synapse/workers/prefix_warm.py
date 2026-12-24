"""A prompt-cache warm-up at a hand-off (WARM_AT_HANDOFF=1, off by default). The new knowledge agent's first request writes the
provider's cache for its fixed prefix (system text up to the caller section, and its tools): a cold write costs the caller
about 0.3 s of first-token time. One 1-token request with that prefix, sent as the agent is entered, writes it while the
search runs. It costs about 2k cache-write tokens per hand-off, counted in the call's ledger under "warm"."""
import asyncio
import logging
import os

from synapse.providers.factory import warm_prefix

log = logging.getLogger(__name__)

WARM_AT_HANDOFF = os.environ.get("WARM_AT_HANDOFF") == "1"
WARM_TIMEOUT_S = 5.0  # a cap on the background request; no reply waits for it
_sdk_warned = False  # the first AttributeError or TypeError of the process was logged at WARNING


def start(agent, deps) -> asyncio.Task | None:
    """Warm the agent's prefix in the background; None when the flag is off or the call is a chat (its prompt note changes the text)."""
    if not WARM_AT_HANDOFF or deps.channel == "chat":
        return None
    return asyncio.create_task(_warm(agent, deps))


async def _warm(agent, deps) -> None:
    try:
        reply = await asyncio.wait_for(warm_prefix(agent.model(), agent._base_instructions, agent.tools), WARM_TIMEOUT_S)
        if reply is not None:
            deps.evidence.ledger.record_sdk("warm", reply.usage, reply.model)
    except Exception as e:  # a missed warm-up costs one cold first request, never the call
        global _sdk_warned
        if isinstance(e, (AttributeError, TypeError)) and not _sdk_warned:  # a private attribute of the SDK that an upgrade moved: said once, not per hand-off
            _sdk_warned = True
            log.warning("call %s: prefix warm-up failed, the SDK may have changed: %s: %s", deps.call_id, type(e).__name__, e)
            return
        log.debug("call %s: prefix warm-up failed: %s", deps.call_id, type(e).__name__)
