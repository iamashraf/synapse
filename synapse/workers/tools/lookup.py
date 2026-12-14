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


async def cards_facts(host, tier: str) -> str:
    """The caller's card rows, once per verification. A failed fetch leaves the text empty and is not retried."""
    if tier == "unverified":
        host._cards = None
        return ""
    if host._cards is None:
        host._cards = ""
        try:
            r = await asyncio.wait_for(host.session.userdata.client.list_cards(), STATUS_WAIT)
            rows = "" if "refused" in r else lines.cards_rows(r["cards"])
            host._cards = "Cards on record: " + rows if rows else ""
        except Exception as e:
            log.warning("call %s: could not fetch the cards: %s", host.session.userdata.call_id, type(e).__name__)
    return host._cards


def cards_rules(host, tier: str) -> str:
    """The rule for the rows, code text for the instructions; only while there are rows."""
    return lines.CARDS_RULE if host._cards else ""


async def refresh_cards(host) -> None:
    """After a freeze: the cards text again, so it shows the new status. Best effort."""
    host._cards = None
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
    return Made(list_cards.__get__(host, type(host)), {"facts": functools.partial(cards_facts, host), "rules": functools.partial(cards_rules, host)})
