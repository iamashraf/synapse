"""The caller's cards: the list_cards tool, the card rows for the caller-data block and the cards rule for the instructions."""
import asyncio
import functools
import logging

from livekit.agents import RunContext, function_tool, llm

from synapse.workers import lines
from synapse.workers.ability import Made
from synapse.workers.base import CallDeps, timed_tool
from synapse.workers.common import safe_tool_result
from synapse.workers.tools.account import bank_down, refusal

log = logging.getLogger(__name__)
STATUS_WAIT = 3.0


async def cards_facts(host, tier: str, wait: bool = True) -> str:
    """The caller's card rows, once per verification. A failed fetch leaves the text empty and is not retried.
    With wait off the fetch runs in the background; when it lands the caller-data block and rules are rebuilt, so a request
    made after that, such as the tool-reply request of the same turn, carries the rows."""
    if tier == "unverified":
        host._cards = host._cards_task = None
        return ""
    if host._cards is None:
        host._cards = ""
        host._cards_task = asyncio.create_task(_fetch_cards(host, host.session.userdata, not wait))
        if wait:
            await host._cards_task
    return host._cards


async def _fetch_cards(host, deps: CallDeps, rebuild: bool) -> None:
    try:
        r = await asyncio.wait_for(deps.client.list_cards(), STATUS_WAIT)
        rows = "" if "refused" in r else lines.cards_rows(r["cards"])
        if host._cards_task is asyncio.current_task():  # not dropped or refreshed meanwhile
            host._cards = lines.CARDS_FACT + rows if rows else ""
            if rebuild and host._cards:
                await host._tell_verification(llm.ChatContext.empty())
    except Exception as e:
        log.warning("call %s: could not fetch the cards: %s", deps.call_id, type(e).__name__)


def cards_rules(host, tier: str) -> str:
    """The rule for the rows, code text for the instructions; only while there are rows."""
    return lines.CARDS_RULE if host._cards else ""


async def refresh_cards(host) -> None:
    """After a freeze: the cards text again, so it shows the new status. Best effort."""
    host._cards = host._cards_task = None
    try:
        await host._tell_verification(llm.ChatContext.empty())
    except Exception as e:
        log.warning("call %s: could not refresh the cards: %s", host.session.userdata.call_id, type(e).__name__)


@function_tool
@timed_tool
async def list_cards(host, context: RunContext[CallDeps]) -> str:
    """List the caller's cards."""
    try:
        async with host.checking(context):
            r = await context.userdata.client.list_cards()
    except Exception as e:
        bank_down(context, e)
    if "refused" in r:
        return refusal(host, r)
    return safe_tool_result("\n".join(f"{c['card']}: {c['kind']} card ending {c['last4']}, {c['status']}" for c in r["cards"]))


def make_list_cards(host) -> Made:
    host._cards = None  # the card rows for the caller-data block; None until fetched for this verification
    host._cards_task = None  # held: the loop keeps only a weak reference
    return Made(list_cards.__get__(host, type(host)), {"facts": functools.partial(cards_facts, host), "rules": functools.partial(cards_rules, host)})
