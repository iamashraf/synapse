"""Agents defined as data: one class, built from the record call-state pinned on the call (synapse.workers.pinned)."""
import functools
from collections.abc import Callable

from synapse.workers.base import SynapseAgent
from synapse.workers.pinned import Pinned, Refused, build, entry_tier, known, lookup, menu, register  # noqa: F401  the one import for workers


class DefinedAgent(SynapseAgent):
    def __init__(self, pinned: Pinned, **kw):
        self.pinned, self.label, self.tags = pinned, pinned.name, pinned.tags  # before the base reads them
        super().__init__(instructions=pinned.text, **kw)

    def granted(self) -> tuple[str, ...]:
        return self.pinned.grants

    async def _offer_connector_tools(self, call_id, turn_ctx=None) -> None:
        """None: a connector needs a grant from both the step and the agent, and a defined agent has none."""


def maker(name: str) -> Callable[..., DefinedAgent] | None:
    """The constructor bound to the pinned agent; None when not pinned; Refused for a refused one."""
    p = lookup(name)
    if p is None:
        return None
    return functools.partial(DefinedAgent, p)
