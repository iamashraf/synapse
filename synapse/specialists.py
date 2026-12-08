"""The specialist registry: plain data that drives the front door's menu check and the call-state service's policy.
Tiers by action live in synapse.tiers.

No LiveKit import: the call-state service imports this module."""
from dataclasses import dataclass

from synapse import tiers

FRONT_DOOR = "front_door"
LABELS = {FRONT_DOOR: "Welcome"}  # display names only, the id never changes; matches agentLabel in the console


@dataclass(frozen=True)
class Specialist:
    name: str
    menu: str  # spoken in the transfer line: "the team for <menu>"
    agent: str  # dotted module:Class; a test checks it resolves
    tier: str
    actions: frozenset[str]  # call-state actions this specialist may run


SPECIALISTS: tuple[Specialist, ...] = ()  # every other agent is a definition; this module goes with front_door


def get(name: str) -> Specialist:
    for s in SPECIALISTS:
        if s.name == name:
            return s
    raise KeyError(name)


def names() -> frozenset[str]:
    return frozenset(s.name for s in SPECIALISTS)


def allowed_actions(agent: str) -> frozenset[str]:
    return frozenset() if agent == FRONT_DOOR else get(agent).actions


def entry_tier(name: str) -> str:
    """The tier needed to be handed to `name`."""
    s = get(name)
    return tiers.entry_tier(s.tier, s.actions)


def action_tier(name: str, action: str) -> str:
    """The tier needed to run `action` as `name`."""
    return tiers.min_tier(action) if action in tiers.MIN_TIER else get(name).tier


