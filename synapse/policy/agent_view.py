"""Which agents exist for a call and what each may do: the agents pinned on that call (synapse/callstate/studiopin.py)."""
from collections.abc import Mapping


class AgentView:
    """The call's pinned agents, for call-state's policy. An agent may run only what its grants give it, each action at the
    stricter of the action's own tier and its tool's; a disabled or unpinned one runs nothing."""

    def __init__(self, studio: Mapping[str, dict] | None = None, disabled: frozenset[str] = frozenset()):
        self.studio, self.disabled = dict(studio or {}), disabled

    def names(self) -> frozenset[str]:
        return frozenset(self.studio) - self.disabled

    def allowed_actions(self, agent: str) -> frozenset[str]:
        return frozenset(self.studio[agent]["action_tiers"]) if agent in self.names() else frozenset()

    def impls(self, agent: str) -> frozenset[str]:
        """The catalogue impls the agent's pinned tools run."""
        return frozenset(t["impl"] for t in self.studio[agent]["tools"].values()) if agent in self.names() else frozenset()

    def connectors(self, agent: str) -> frozenset[str]:
        """The connector tools the agent's pinned definition lists."""
        return frozenset(self.studio[agent]["definition"].get("connectors", ())) if agent in self.names() else frozenset()

    def entry_tier(self, agent: str) -> str:
        return self.studio.get(agent, {}).get("entry_tier", "strong_verified")

    def action_tier(self, agent: str, action: str) -> str:
        return self.studio.get(agent, {}).get("action_tiers", {}).get(action, "strong_verified")


NO_AGENTS = AgentView()  # a call that pinned none
