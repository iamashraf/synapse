"""Account tools for an agent: balance, recent transactions and a dispute. Reads go to call-state; disputes are off until
they get their own confirmation in call-state, which refuses open_dispute for every caller."""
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
        """The caller's most recent transactions, newest first. Each has a handle such as txn-1 for open_dispute."""
        try:
            async with self.checking(context):
                r = await context.userdata.client.list_transactions()
        except Exception:
            return DOWN
        if "refused" in r:
            return self._refusal(r)
        return safe_tool_result("\n".join(f"{t['txn']}: {t['posted']}, {t['amount']}, {t['description']}" for t in r["transactions"]))

    @function_tool
    @timed_tool
    async def open_dispute(self, context: RunContext[CallDeps], txn: str, reason: str) -> str:
        """Ask to dispute a transaction. Disputes are not available on this line yet.

        Args:
            txn: the transaction handle from list_transactions, for example txn-2
            reason: the caller's reason, in a few words
        """
        # nothing is read back or asked: call-state refuses open_dispute ("not available") until it has a confirmation
        return "Refused: disputes are not available on this line yet. Do not retry; tell the caller and offer the branch or app."
