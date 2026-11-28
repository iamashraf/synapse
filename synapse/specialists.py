"""The specialist registry: plain data that drives the front door's menu check and the call-state service's policy.

No LiveKit import: the call-state service imports this module."""
import os
from dataclasses import dataclass, field

FRONT_DOOR = "front_door"
READ_ONLY: frozenset[str] = frozenset({"list_cards", "get_balance", "list_transactions"})  # the only actions known not to change bank state; anything else is state-changing
TIERS = ("unverified", "voice_verified", "strong_verified")


@dataclass(frozen=True)
class Specialist:
    name: str
    menu: str  # spoken in the transfer line: "the team for <menu>"
    agent: str  # dotted module:Class; a test checks it resolves
    tier: str
    actions: frozenset[str]  # call-state actions this specialist may run
    voice_actions: frozenset[str] = field(default_factory=frozenset)  # actions (and entry) a voice match may reach while voice_block() is on


SPECIALISTS: tuple[Specialist, ...] = (
    Specialist("lost_card", "cards, balances and recent transactions", "synapse.workers.lost_card:LostCard", "strong_verified",
               frozenset({"list_cards", "request_freeze", "confirm_freeze", "freeze_card", "get_balance", "list_transactions",
                         "open_dispute", "request_order_card", "confirm_order_card", "order_card"}),
               # 7e ruling (spec C2): blocking a card is protective, so an enrolled voice match is enough for it; account data,
               # a replacement order and a dispute stay strong_verified. docs/decisions/0066 addendum lists the table.
               frozenset({"list_cards", "request_freeze", "confirm_freeze", "freeze_card"})),
    # a search is not a call-state action, and both agents share the one knowledge index
    Specialist("products_loans", "products and loans", "synapse.workers.knowledge:ProductsLoans", "unverified", frozenset()),
    Specialist("general_help", "general questions about the bank", "synapse.workers.knowledge:GeneralHelp", "unverified", frozenset()),
)


def state_changing(action: str) -> bool:
    return action not in READ_ONLY


def get(name: str) -> Specialist:
    for s in SPECIALISTS:
        if s.name == name:
            return s
    raise KeyError(name)


def names() -> frozenset[str]:
    return frozenset(s.name for s in SPECIALISTS)


def allowed_actions(agent: str) -> frozenset[str]:
    return frozenset() if agent == FRONT_DOOR else get(agent).actions


def voice_block() -> bool:
    """Voice-match access to the block step is on with the enrolment switch (one setting for call-state and the worker)."""
    return os.environ.get("SYNAPSE_VOICE_ENROL") == "1"


# The one place that says what each action needs: key -> (minimum tier, may SYNAPSE_VOICE_AS_STRONG satisfy it).
# The block step is voice_verified only while voice_block() is on. Enrolment and forget destroy or create the voice factor
# itself, so they are judged on the tier the call really recorded.
BLOCK = ("list_cards", "request_freeze", "confirm_freeze", "freeze_card")
MIN_TIER: dict[str, tuple[str, bool]] = {
    **dict.fromkeys(BLOCK, ("voice_verified", True)),
    **dict.fromkeys(("get_balance", "list_transactions", "open_dispute", "request_order_card", "confirm_order_card", "order_card",
                     "memory.recall", "card.last4", "handoff", "verify", "tool.connector_call"), ("strong_verified", True)),
    **dict.fromkeys(("voice.enrol", "forget_me", "forget_voiceprint", "memory.forget"), ("strong_verified", False)),
}


def voice_as_strong() -> bool:
    """Demo switch: a voice_verified caller satisfies a strong_verified requirement the table marks overridable."""
    return os.environ.get("SYNAPSE_VOICE_AS_STRONG") == "1"


def min_tier(key: str) -> str:
    need = MIN_TIER[key][0]
    return need if need != "voice_verified" or voice_block() else "strong_verified"


def tier_ok(have: str, key: str, need: str | None = None) -> bool:
    """Whether `have` meets `key`'s requirement (`need` replaces the table's for a per-specialist entry or action)."""
    need = need or min_tier(key)
    return meets_tier(have, need) or (MIN_TIER.get(key, ("", False))[1] and need == "strong_verified" and have == "voice_verified" and voice_as_strong())


def admitted_by_flag(have: str, key: str, need: str | None = None) -> bool:
    """True when `have` passes only because of the demo switch."""
    return tier_ok(have, key, need) and not meets_tier(have, need or min_tier(key))


def entry_tier(name: str) -> str:
    """The tier needed to be handed to `name`."""
    s = get(name)
    return "voice_verified" if voice_block() and s.voice_actions else s.tier


def action_tier(name: str, action: str) -> str:
    """The tier needed to run `action` as `name`."""
    return min_tier(action) if action in MIN_TIER else get(name).tier


def meets_tier(have: str, need: str) -> bool:
    return TIERS.index(have) >= TIERS.index(need)
