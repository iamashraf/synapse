"""Identity tiers by action: what each call-state action needs. Names no agent.

No LiveKit import: the call-state service imports this module."""
import os
from collections.abc import Iterable

TIERS = ("unverified", "voice_verified", "strong_verified")


def voice_block() -> bool:
    """Voice-match access to the block step is on with the enrolment switch (one setting for call-state and the worker)."""
    return os.environ.get("SYNAPSE_VOICE_ENROL") == "1"


# The one place that says what each action needs: key -> (minimum tier, may SYNAPSE_VOICE_AS_STRONG satisfy it).
# The block step is voice_verified only while voice_block() is on. Enrolment and forget destroy or create the voice factor
# itself, so they are judged on the tier the call really recorded.
BLOCK = ("list_cards", "request_freeze", "confirm_freeze", "freeze_card")
MIN_TIER: dict[str, tuple[str, bool]] = {
    **dict.fromkeys(BLOCK, ("voice_verified", True)),
    **dict.fromkeys(("get_balance", "list_transactions", "request_dispute", "confirm_dispute", "open_dispute", "request_order_card", "confirm_order_card", "order_card",
                     "memory.recall", "card.last4", "handoff", "verify", "tool.connector_call"), ("strong_verified", True)),
    **dict.fromkeys(("voice.enrol", "forget_me", "forget_voiceprint", "memory.forget"), ("strong_verified", False)),
}


def voice_as_strong() -> bool:
    """Demo switch: a voice_verified caller satisfies a strong_verified requirement the table marks overridable."""
    return os.environ.get("SYNAPSE_VOICE_AS_STRONG") == "1"


def min_tier(key: str) -> str:
    need = MIN_TIER[key][0]
    return need if need != "voice_verified" or voice_block() else "strong_verified"


def meets_tier(have: str, need: str) -> bool:
    return TIERS.index(have) >= TIERS.index(need)


def stricter(a: str, b: str) -> str:
    return a if meets_tier(a, b) else b


def tier_ok(have: str, key: str, need: str | None = None) -> bool:
    """Whether `have` meets `key`'s requirement (`need` replaces the table's for an agent's entry or action)."""
    need = need or min_tier(key)
    return meets_tier(have, need) or (MIN_TIER.get(key, ("", False))[1] and need == "strong_verified" and have == "voice_verified" and voice_as_strong())


def admitted_by_flag(have: str, key: str, need: str | None = None) -> bool:
    """True when `have` passes only because of the demo switch."""
    return tier_ok(have, key, need) and not meets_tier(have, need or min_tier(key))


def entry_tier(declared: str, actions: Iterable[str]) -> str:
    """The tier needed to be handed to an agent that declares `declared` and may run `actions`.
    While the voice block is on, an agent that runs a block action is entered at voice_verified; this only ever lowers entry,
    and each action still checks its own tier."""
    if voice_block() and set(actions) & set(BLOCK):
        return min(declared, "voice_verified", key=TIERS.index)
    return declared


def action_tier(action: str, tool_tier: str) -> str:
    """The tier an action run through a granted tool needs: the stricter of the table and the tool's own tier."""
    return stricter(min_tier(action) if action in MIN_TIER else "strong_verified", tool_tier)
