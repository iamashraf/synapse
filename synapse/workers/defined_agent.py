"""Agents defined as data: one class, built from the record call-state pinned on the call (synapse.workers.pinned)."""
import functools
from collections.abc import Callable

from synapse.guard.profile import output_checks
from synapse.workers import mcp_tools, providers_wiring
from synapse.workers.base import SynapseAgent
from synapse.workers.pinned import Pinned, Refused, build, entry_tier, known, lookup, menu, register  # noqa: F401  the one import for workers


class DefinedAgent(SynapseAgent):
    def __init__(self, pinned: Pinned, **kw):
        self.pinned, self.label, self.tags = pinned, pinned.name, pinned.tags  # before the base reads them
        self.screen_level = pinned.guard.screen if pinned.guard else "standard"
        self.verdict_gate = pinned.guard.verdict_gate if pinned.guard else "state_changing"
        self.min_delay_s, self.max_tool_steps = pinned.min_delay_s, pinned.max_tool_steps
        own = {} if pinned.interruptions else {"turn_handling": {"interruption": {"enabled": False}}}
        if model := providers_wiring.agent_llm(pinned.model_role):
            own["llm"], self.sampling = model
        if speech := providers_wiring.agent_tts(pinned.speed):
            own["tts"] = speech
        super().__init__(**{"instructions": pinned.text, **own, **kw})  # replay and sim pass a candidate text

    def make_checks(self):
        return [*super().make_checks(), *(output_checks(self.pinned.guard) if self.pinned.guard else ())]

    def granted(self) -> tuple[str, ...]:
        return self.pinned.grants

    def http_tools(self) -> list:
        return mcp_tools.make_tools(self, self.pinned.http)

    def connector_grants(self) -> tuple[str, ...]:
        return self.pinned.connectors


def maker(name: str) -> Callable[..., DefinedAgent] | None:
    """The constructor bound to the pinned agent; None when not pinned; Refused for a refused one."""
    p = lookup(name)
    if p is None:
        return None
    return functools.partial(DefinedAgent, p)
