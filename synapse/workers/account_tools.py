"""Account tools for an agent: balance and recent transactions, read from call-state. Disputes are not offered to the model."""
import logging

from livekit.agents import RunContext, StopResponse, function_tool

from synapse.workers.base import CallDeps, timed_tool
from synapse.workers.common import safe_tool_result

log = logging.getLogger(__name__)

def bank_down(context: RunContext[CallDeps], error: BaseException | None = None):
    """Call-state is unreachable: the fixed line is said, with the offer of a person where the agent can hand the call over,
    and the model adds nothing."""
    log.warning("call %s: bank_down code=bank_unreachable error=%s", getattr(context.userdata, "call_id", "?"),
                type(error).__name__ if error else "-")
    ln = context.userdata.lines
    offer = any(getattr(t, "id", None) == "request_human" for t in getattr(getattr(context.session, "current_agent", None), "tools", ()))
    context.session.say(f"{ln.BANK_DOWN} {ln.HUMAN_OFFER}" if offer else ln.BANK_DOWN)
    raise StopResponse()


class AccountTools:
    """Mix in before SynapseAgent: `self.checking` and `self._refusal` come from there and from the specialist."""

    @function_tool
    @timed_tool
    async def check_balance(self, context: RunContext[CallDeps]) -> str:
        """The caller's balance across their accounts."""
        try:
            async with self.checking(context):
                r = await context.userdata.client.get_balance()
        except Exception as e:
            bank_down(context, e)
        return self._refusal(r) if "refused" in r else f"The balance is {r['balance']} pounds."

    @function_tool
    @timed_tool
    async def list_transactions(self, context: RunContext[CallDeps]) -> str:
        """The caller's most recent transactions, newest first."""
        try:
            async with self.checking(context):
                r = await context.userdata.client.list_transactions()
        except Exception as e:
            bank_down(context, e)
        if "refused" in r:
            return self._refusal(r)
        return safe_tool_result("\n".join(f"{t['txn']}: {t['posted']}, {t['amount']}, {t['description']}" for t in r["transactions"]))
