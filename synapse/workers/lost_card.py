"""The lost-card agent: bank tools are calls to the call-state service; memory recall goes to the memory service."""
from livekit.agents import RunContext, StopResponse, function_tool

from synapse.workers.base import CallDeps, SynapseAgent
from synapse.workers.common import format_memory, is_yes, safe_tool_result

# shortcut: plain HTTP on loopback; per-call worker token in dispatch metadata
KEYPAD_HINT = "Tell the caller to enter their details on the on-screen keypad."


class LostCard(SynapseAgent):
    label = "lost_card"

    def __init__(self, **kw):
        super().__init__(**kw)
        self._pending = None  # card handle whose read-back was just spoken; the next turn may confirm it

    async def on_user_turn_completed(self, turn_ctx, new_message):
        card, self._pending = self._pending, None
        if card and is_yes(new_message.text_content):
            try:
                await self.session.userdata.client.confirm_freeze(card)  # on failure freeze_card is simply refused
            except Exception:
                pass
        await super().on_user_turn_completed(turn_ctx, new_message)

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
        """Ask to freeze a card. The system reads it back to the caller and waits for their yes.

        Args:
            card: the card handle from list_cards, for example card-1
        """
        if not self._claim_turn("action"):  # a transfer started this turn: nothing is asked or read back
            raise StopResponse()
        try:
            r = await context.userdata.client.request_freeze(card)
        except Exception:
            return "Cannot reach the bank right now. Tell the caller you cannot help at the moment."
        if "refused" in r:
            return self._refusal(r)
        self._pending = card
        context.session.say(f"I will freeze your {r['kind']} card ending {r['last4']}. Do you want me to go ahead?")
        raise StopResponse()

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

    @function_tool
    async def freeze_card(self, context: RunContext[CallDeps], card: str) -> str:
        """Freeze a card, only after the caller said yes to the read-back.

        Args:
            card: the card handle from list_cards, for example card-1
        """
        if not self._claim_turn("action"):
            raise StopResponse()
        try:
            r = await context.userdata.client.freeze_card(card)
        except Exception:
            return "Cannot reach the bank right now. Tell the caller you cannot help at the moment."
        if "refused" in r:
            return self._refusal(r)
        return safe_tool_result(f"{r['card']} is now {r['status']}")
