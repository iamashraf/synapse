"""Account tools for an agent: balance, recent transactions and a dispute. Reads go to call-state; the dispute is a
state-changing action, confirmed by code (read-back, the caller's yes) before it runs, as a freeze is."""
import logging

from livekit.agents import RunContext, StopResponse, function_tool
from livekit.agents.llm import ToolResult

from synapse.workers import lines
from synapse.workers.base import CallDeps, timed_tool
from synapse.workers.common import answer, safe_tool_result
from synapse.workers.confirm import ConfirmedAction

log = logging.getLogger(__name__)
DOWN = "Cannot reach the bank right now. Tell the caller you cannot help at the moment."


async def _yes_confirmed(context: RunContext[CallDeps], readback: str, word: str, last4: str, act):
    """Read `readback` back, wait for the caller's spoken yes, then run `act`. Returns the action's answer, or None
    when there was no yes (the caller is told by code). The confirmation lives in this worker: no model step runs in it."""
    async def confirm():
        return {"confirmed": True}
    try:
        outcome = await ConfirmedAction(readback, confirm, act, decide=lambda text: answer(text, word, last4),
                                        ask_again=lines.action_ask_again(), channel=context.userdata.channel)
    except Exception as e:  # no read-back, or the task failed or was cancelled: nothing was done
        log.warning("call %s: confirmation failed: %s", context.userdata.call_id, type(e).__name__)
        context.session.say(lines.action_failed())
        raise StopResponse() from None
    if outcome.result is None:
        context.session.say(lines.action_not_confirmed())
        raise StopResponse()
    return outcome.result


class AccountTools:
    """Mix in before SynapseAgent: `self.checking` and `self._refusal` come from there and from the specialist."""

    _txns: dict[str, dict] = {}  # this call's last list_transactions, by handle: what the dispute read-back says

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
        self._txns = {t["txn"]: t for t in r["transactions"]}
        return safe_tool_result("\n".join(f"{t['txn']}: {t['posted']}, {t['amount']}, {t['description']}" for t in r["transactions"]))

    @function_tool
    @timed_tool
    async def open_dispute(self, context: RunContext[CallDeps], txn: str, reason: str) -> str | ToolResult:
        """Ask to dispute a transaction. The system reads it back to the caller, waits for their yes and does it itself.

        Args:
            txn: the transaction handle from list_transactions, for example txn-2
            reason: the caller's reason, in a few words
        """
        if not self._claim_turn("action"):
            raise StopResponse()
        t = self._txns.get(txn)
        if t is None:
            return "Refused: unknown transaction. Call list_transactions first."
        client = context.userdata.client
        async with context.userdata.freeze_lock:  # one confirmation at a time per call
            r = await _yes_confirmed(context, lines.dispute_readback(t["amount"], t["description"], t["posted"]), "dispute", "",
                                     lambda: client.open_dispute(txn, reason[:200]))
        if "refused" in r:
            context.session.say(lines.action_failed())
            raise StopResponse()
        context.session.say(lines.dispute_done())
        return ToolResult("The dispute was opened and the system has already told the caller. Do not repeat it.", reply_required=False)
