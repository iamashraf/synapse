"""The front-door agent: routes the caller to a team. It has no bank tools."""
from synapse.workers.base import SynapseAgent


class FrontDoor(SynapseAgent):
    label = "front_door"
    GRANTED = ("check_verification", "verify_caller", "forget_me")
