"""The specialist registry: plain data that drives the front door's menu check and the call-state service's policy.

No LiveKit import: the call-state service imports this module."""
from dataclasses import dataclass

FRONT_DOOR = "front_door"
STATE_CHANGING: frozenset[str] = frozenset({"request_freeze", "confirm_freeze", "freeze_card"})  # actions that change bank state
TIERS = ("unverified", "voice_verified", "strong_verified")


@dataclass(frozen=True)
class Specialist:
    name: str
    menu: str  # spoken in the transfer line: "the team for <menu>"
    agent: str  # dotted module:Class; a test checks it resolves
    tier: str
    actions: frozenset[str]  # call-state actions this specialist may run


SPECIALISTS: tuple[Specialist, ...] = (
    Specialist("lost_card", "lost or stolen cards", "synapse.workers.lost_card:LostCard", "voice_verified",
               frozenset({"list_cards", "request_freeze", "confirm_freeze", "freeze_card"})),
)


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
