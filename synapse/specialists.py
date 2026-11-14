"""The specialist registry: plain data that drives the front door's menu check and the call-state service's policy.

No LiveKit import: the call-state service imports this module."""
from dataclasses import dataclass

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


SPECIALISTS: tuple[Specialist, ...] = (
    Specialist("lost_card", "lost or stolen cards", "synapse.workers.lost_card:LostCard", "strong_verified",
               frozenset({"list_cards", "request_freeze", "confirm_freeze", "freeze_card", "get_balance", "list_transactions",
                         "open_dispute", "request_order_card", "confirm_order_card", "order_card"})),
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


def meets_tier(have: str, need: str) -> bool:
    return TIERS.index(have) >= TIERS.index(need)
