"""Agents defined as data: one class, built from the record call-state pinned on the call (synapse.workers.pinned)."""
import functools
import logging
from collections.abc import Callable

from synapse.guard.profile import output_checks
from synapse.workers import mcp_tools, providers_wiring
from synapse.workers.base import SynapseAgent
from synapse.workers.output import MaskCheck
from synapse.workers.pinned import Pinned, Refused, build, entry_tier, known, lookup, menu, register  # noqa: F401  the one import for workers

log = logging.getLogger(__name__)


class DefinedAgent(SynapseAgent):
    def __init__(self, pinned: Pinned, **kw):
        self.pinned, self.label, self.tags = pinned, pinned.name, pinned.tags  # before the base reads them
        self.screen_level = pinned.guard.screen if pinned.guard else "standard"
        self.verdict_gate = pinned.guard.verdict_gate if pinned.guard else "state_changing"
        self.slots, self.vocab, self.policy_version = pinned.slots, pinned.vocab, pinned.policy_version
        self.min_delay_s, self.max_tool_steps = pinned.min_delay_s, pinned.max_tool_steps
        own = {} if pinned.interruptions else {"turn_handling": {"interruption": {"enabled": False}}}
        if model := providers_wiring.agent_llm(pinned.model_role):
            own["llm"], self.sampling = model
        if speech := providers_wiring.agent_tts(pinned.speed):
            own["tts"] = speech
        super().__init__(**{"instructions": pinned.text, **own, **kw})  # replay and sim pass a candidate text

    def make_checks(self):
        checks = super().make_checks()
        if not self.pinned.guard:
            return checks
        for c in checks:
            if isinstance(c, MaskCheck):
                c.report = self._report_reply  # the speech mask acts before the profile's extra mask, so it reports too
        return [*checks, *output_checks(self.pinned.guard, self._report_reply)]

    def _report_reply(self, code: str) -> None:
        """An output check acted: one audit row by its rule id, never the text. Best effort, in the background."""
        try:
            self.session.userdata.client.refused_soon(code)
        except Exception as e:  # a missing session or loop must never cost the reply
            log.warning("reply guard report failed: %s", type(e).__name__)

    def granted(self) -> tuple[str, ...]:
        return self.pinned.grants

    def has_data_tool(self) -> bool:
        return super().has_data_tool() or bool(self.pinned.http or self.pinned.connectors)  # an MCP or connector tool is a data tool too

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
