"""The lost-card agent: bank tools are calls to the call-state service; memory recall goes to the memory service."""
import logging

from livekit.agents import RunContext, StopResponse, function_tool

from synapse.workers import lines
from synapse.workers.base import CallDeps, SynapseAgent
from synapse.workers.common import format_memory, safe_tool_result
from synapse.workers.confirm import ConfirmedAction
from synapse.workers.lines import readback

# shortcut: plain HTTP on loopback; per-call worker token in dispatch metadata
log = logging.getLogger(__name__)
KEYPAD_HINT = "Tell the caller to enter their details on the on-screen keypad."


class LostCard(SynapseAgent):
    label = "lost_card"

    def _refusal(self, r):
        why = r["refused"]
        return f"Refused: {why}. " + (KEYPAD_HINT if "unverified" in why else "Do not retry; explain to the caller.")

    @function_tool
    async def list_cards(self, context: RunContext[CallDeps]) -> str:
        """List the caller's cards."""
        try:
            r = await context.userdata.client.list_cards()
        except Exception:
            return "Cannot reach the bank right now. Tell the caller you cannot help at the moment."
        if "refused" in r:
            return self._refusal(r)
        return safe_tool_result("\n".join(f"{c['card']}: {c['kind']} card ending {c['last4']}, {c['status']}" for c in r["cards"]))

    @function_tool
    async def request_freeze(self, context: RunContext[CallDeps], card: str) -> str:
        """Ask to freeze a card. The system reads it back to the caller, waits for their yes and does the freeze itself.

        Args:
            card: the card handle from list_cards, for example card-1
        """
        if not self._claim_turn("action"):  # a transfer started this turn: nothing is asked or read back
            raise StopResponse()
        client = context.userdata.client
        try:
            r = await client.request_freeze(card)
        except Exception:
            return "Cannot reach the bank right now. Tell the caller you cannot help at the moment."
        if "refused" in r:
            return self._refusal(r)
        kind, last4 = r["kind"], r["last4"]
        try:  # readback refuses a kind or last 4 that is not plain data: then nothing is read and nothing is frozen
            outcome = await ConfirmedAction(readback(kind, last4), lambda: client.confirm_freeze(card),
                                            lambda: client.freeze_card(card))
        except Exception as e:  # no read-back, or the task failed or was cancelled: nothing was frozen
            log.warning("call %s: freeze confirmation failed: %s", context.userdata.call_id, type(e).__name__)
            context.session.say(lines.FREEZE_FAILED)
            raise StopResponse()
        if outcome.result is None:  # no yes: said no, said something else, stayed silent, or the read-back was cut off
            context.session.say(lines.FREEZE_NOT_CONFIRMED)
            raise StopResponse()
        if "refused" in outcome.result:  # the bank refused after a yes, or was down: said by code, the model says no more
            context.session.say(lines.FREEZE_FAILED)
            raise StopResponse()
        return safe_tool_result(f"{kind} card ending {last4} is now frozen")

    @function_tool
    async def recall_memory(self, context: RunContext[CallDeps], query: str) -> str:
        """Search this caller's earlier calls. Works only once the caller is verified.

        Args:
            query: a few keywords
        """
        try:
            return format_memory(await context.userdata.memory.recall(query))
        except Exception:
            return "Earlier calls are not available right now."
