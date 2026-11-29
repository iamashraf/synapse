"""Which agents exist for a call and what each may do: the built-in specialists plus the studio agents pinned on that
call (synapse/callstate/studiopin.py). BUILTIN is exactly today's specialists table."""
from collections.abc import Mapping

from synapse import specialists


class AgentView:
    """Built-in specialists plus the call's pinned studio agents, for call-state's policy. A studio agent may run only the
    actions its grants give it, each at the stricter of the action's own tier and its tool's; a disabled one runs nothing."""

    def __init__(self, studio: Mapping[str, dict] | None = None, disabled: frozenset[str] = frozenset()):
        self.studio, self.disabled = dict(studio or {}), disabled

    def names(self) -> frozenset[str]:
        return specialists.names() | (frozenset(self.studio) - self.disabled)

    def is_studio(self, name: str) -> bool:
        return name in self.studio and name not in specialists.names() | {specialists.FRONT_DOOR}

    def allowed_actions(self, agent: str) -> frozenset[str]:
        if self.is_studio(agent):
            return frozenset() if agent in self.disabled else frozenset(self.studio[agent]["action_tiers"])
        if agent != specialists.FRONT_DOOR and agent not in specialists.names():
            return frozenset()  # default deny: a name nothing pinned
        return specialists.allowed_actions(agent)

    def entry_tier(self, agent: str) -> str:
        return self.studio[agent]["entry_tier"] if self.is_studio(agent) else specialists.entry_tier(agent)

    def action_tier(self, agent: str, action: str) -> str:
        if self.is_studio(agent):
            return self.studio[agent]["action_tiers"].get(action, "strong_verified")
        return specialists.action_tier(agent, action)


BUILTIN = AgentView()
