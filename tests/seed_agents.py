"""The front_door seed, built as a call builds it, for tests that need the entry agent."""
from synapse.studio.load_agent import load_agent
from synapse.workers.defined_agent import DefinedAgent


class _ByLabel(type):
    """isinstance(x, FrontDoor) also holds for the agent the worker itself resolved from the call's pin."""

    def __instancecheck__(cls, obj) -> bool:
        return isinstance(obj, DefinedAgent) and obj.label == "front_door"


class FrontDoor(DefinedAgent, metaclass=_ByLabel):
    label = "front_door"

    def __init__(self, **kw):
        super().__init__(load_agent("front_door").args[0], **kw)
