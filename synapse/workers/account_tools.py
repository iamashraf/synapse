"""Account tools for an agent: balance and recent transactions, read from call-state. Disputes are not offered to the model:
call-state refuses open_dispute for every caller until it has a confirmation of its own."""
import logging

from livekit.agents import RunContext, StopResponse, function_tool

from synapse.workers.base import CallDeps, timed_tool
from synapse.workers.common import safe_tool_result

log = logging.getLogger(__name__)

def bank_down(context: RunContext[CallDeps]):
    """Call-state is unreachable: code says the fixed line and the model says nothing more (as KNOWLEDGE_DOWN)."""
    log.warning("call %s: bank_down code=bank_unreachable", getattr(context.userdata, "call_id", "?"))  # fixed code, never the error text
    context.session.say(context.userdata.lines.BANK_DOWN)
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
        except Exception:
            bank_down(context)
        return self._refusal(r) if "refused" in r else f"The balance is {r['balance']} pounds."

    @function_tool
    @timed_tool
    async def list_transactions(self, context: RunContext[CallDeps]) -> str:
        """The caller's most recent transactions, newest first."""
        try:
            async with self.checking(context):
                r = await context.userdata.client.list_transactions()
        except Exception:
            bank_down(context)
        if "refused" in r:
            return self._refusal(r)
        return safe_tool_result("\n".join(f"{t['txn']}: {t['posted']}, {t['amount']}, {t['description']}" for t in r["transactions"]))
