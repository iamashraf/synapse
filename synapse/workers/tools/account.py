"""Account tools: balance and recent transactions, read from call-state; and the two answers every bank tool shares."""
import logging
from typing import NoReturn

from livekit.agents import RunContext, StopResponse, function_tool

from synapse.workers import lines
from synapse.workers.ability import Made
from synapse.workers.base import CallDeps, timed_tool
from synapse.workers.common import safe_tool_result

log = logging.getLogger(__name__)


def bank_down(context: RunContext[CallDeps], error: BaseException | None = None) -> NoReturn:
    """Call-state is unreachable: the fixed line is said, with the offer of a person where the agent can hand the call over,
    and the model adds nothing."""
    log.warning("call %s: bank_down code=bank_unreachable error=%s", getattr(context.userdata, "call_id", "?"),
                type(error).__name__ if error else "-")
    ln = context.userdata.lines
    offer = any(getattr(t, "id", None) == "request_human" for t in getattr(getattr(context.session, "current_agent", None), "tools", ()))
    context.session.say(f"{ln.BANK_DOWN} {ln.HUMAN_OFFER}" if offer else ln.BANK_DOWN)
    raise StopResponse()


def refusal(host, r):
    why = r["refused"]
    try:
        hint = host.session.userdata.lines.KEYPAD_HINT
    except (RuntimeError, AttributeError):
        hint = lines.KEYPAD_HINT
    return f"Refused: {why}. " + (hint if "unverified" in why else "Do not retry; explain to the caller.")


@function_tool
@timed_tool
async def check_balance(host, context: RunContext[CallDeps]) -> str:
    """The caller's balance across their accounts."""
    try:
        async with host.checking(context):
            r = await context.userdata.client.get_balance()
    except Exception as e:
        bank_down(context, e)
    return refusal(host, r) if "refused" in r else f"The balance is {r['balance']} pounds."


@function_tool
@timed_tool
async def list_transactions(host, context: RunContext[CallDeps]) -> str:
    """The caller's most recent transactions, newest first."""
    try:
        async with host.checking(context):
            r = await context.userdata.client.list_transactions()
    except Exception as e:
        bank_down(context, e)
    if "refused" in r:
        return refusal(host, r)
    return safe_tool_result("\n".join(f"{t['txn']}: {t['posted']}, {t['amount']}, {t['description']}" for t in r["transactions"]))


def make_check_balance(host) -> Made:
    return Made(check_balance.__get__(host, type(host)))


def make_list_transactions(host) -> Made:
    return Made(list_transactions.__get__(host, type(host)))
