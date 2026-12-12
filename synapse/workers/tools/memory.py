"""Recall of this caller's earlier calls, from the memory service."""
import logging

import httpx
from livekit.agents import RunContext, function_tool

from synapse.workers.ability import Made
from synapse.workers.base import CallDeps, timed_tool
from synapse.workers.common import format_memory
from synapse.workers.tools.account import refusal

log = logging.getLogger(__name__)


def _detail(response: httpx.Response):
    """The `detail` of the memory service's JSON error; None for any other body."""
    try:
        return response.json().get("detail")
    except (ValueError, AttributeError):
        return None


@function_tool
@timed_tool
async def recall_memory(host, context: RunContext[CallDeps], query: str) -> str:
    """Search this caller's earlier calls. Call it whenever the caller asks about an earlier call: the service checks who
    the caller is and refuses when it must.

    Args:
        query: a few keywords
    """
    try:
        if context.userdata.client.guard_unsent:  # a flagged turn not yet recorded in call-state: fail closed
            return refusal(host, {"refused": "call locked"})
        async with host.checking(context):
            entries = await context.userdata.memory.recall(query)
        log.info("call %s: recall_memory returned %d entries", context.userdata.call_id, len(entries))
        return format_memory(entries)
    except httpx.HTTPStatusError as e:
        detail = _detail(e.response) if e.response.status_code == 403 else None
        if detail == "caller not verified":
            return refusal(host, {"refused": "caller unverified"})
        if detail == "call locked":
            return refusal(host, {"refused": "call locked"})
        return "Earlier calls are not available right now."
    except Exception as e:
        log.warning("call %s: recall failed: %s", context.userdata.call_id, type(e).__name__)
        return "Earlier calls are not available right now."


def make_recall_memory(host) -> Made:
    return Made(recall_memory.__get__(host, type(host)))
