"""Studio agents pinned on a call (piece 35 Tasks 1, 2, 6, cut down; ADR 0155).

A studio flow locks each studio agent it names (`agent:<name>` plus its tools). When the bundle is loaded, every such
agent is copied out of the verified bundle into a plain record: its definition, its tool bodies, the sha256 of the prompt
the composer makes from them, the call-state actions its grants allow and the tier each needs. The record is pinned on the
call with the flow, so a later bundle never changes a call in progress. Call-state's policy reads only this record for a
studio agent (AgentView); the worker rebuilds the prompt and must get the same sha256 or it refuses the agent."""
from collections.abc import Mapping

from synapse import specialists
from synapse.policy.agent_view import AgentView  # noqa: F401  (re-exported for call-state)
from synapse.studio import catalogue
from synapse.studio.activeset import ActiveSet
from synapse.studio.compose import compose_studio


class PinError(Exception):
    pass


def _stricter(a: str, b: str) -> str:
    return a if specialists.TIERS.index(a) >= specialists.TIERS.index(b) else b


def pin_agents(locks: Mapping[str, dict], aset: ActiveSet) -> dict[str, dict]:
    """The pinned record of every studio agent the locks name; PinError when a lock does not match the bundle."""
    out = {}
    for key, lock in sorted(locks.items()):
        kind, _, name = key.partition(":")
        if kind != "agent":
            continue
        got = aset.agents.get(name)
        if got is None or (got[0].version, got[0].sha256) != (lock.get("version"), lock.get("sha256")):
            raise PinError("agent lock")
        lk, a = got
        tools = {g: aset.tools[g][1] for g in a.grants}
        tiers: dict[str, str] = {}
        for td in tools.values():
            impl = catalogue.get(td.impl)
            for action in impl.call_actions:
                need = specialists.min_tier(action) if action in specialists.MIN_TIER else "strong_verified"
                tiers[action] = _stricter(_stricter(need, td.config.min_tier), tiers.get(action, "unverified"))
        out[name] = {"version": lk.version, "sha256": lk.sha256, "definition": a.model_dump(mode="json"),
                     "tools": {g: td.model_dump(mode="json") for g, td in tools.items()},
                     "system_sha256": compose_studio(a, tools).system_sha256,
                     "entry_tier": a.entry_tier, "action_tiers": dict(sorted(tiers.items())),
                     "catalogue_sha256": aset.catalogue_sha256, "floor_sha256": aset.floor_sha256,
                     "packs_sha256": aset.packs_sha256}
    return out
