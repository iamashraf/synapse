"""Account tools for an agent: balance and recent transactions, read from call-state. Disputes are not offered to the model:
call-state refuses open_dispute for every caller until it has a confirmation of its own."""
from livekit.agents import RunContext, function_tool

from synapse.workers.base import CallDeps, timed_tool
from synapse.workers.common import safe_tool_result

DOWN = "Cannot reach the bank right now. Tell the caller you cannot help at the moment."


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
            return DOWN
        return self._refusal(r) if "refused" in r else f"The balance is {r['balance']} pounds."

    @function_tool
    @timed_tool
    async def list_transactions(self, context: RunContext[CallDeps]) -> str:
        """The caller's most recent transactions, newest first."""
        try:
            async with self.checking(context):
                r = await context.userdata.client.list_transactions()
        except Exception:
            return DOWN
        if "refused" in r:
            return self._refusal(r)
        return safe_tool_result("\n".join(f"{t['txn']}: {t['posted']}, {t['amount']}, {t['description']}" for t in r["transactions"]))
