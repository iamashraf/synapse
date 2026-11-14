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
    Specialist("lost_card", "lost or stolen cards", "synapse.workers.lost_card:LostCard", "strong_verified",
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


def entry_tier(name: str) -> str:
    """The tier needed to be handed to `name`."""
    s = get(name)
    return "voice_verified" if voice_block() and s.voice_actions else s.tier


def action_tier(name: str, action: str) -> str:
    """The tier needed to run `action` as `name`."""
    s = get(name)
    return "voice_verified" if voice_block() and action in s.voice_actions else s.tier


def meets_tier(have: str, need: str) -> bool:
    return TIERS.index(have) >= TIERS.index(need)
