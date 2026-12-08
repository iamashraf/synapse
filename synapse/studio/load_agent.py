"""A seed definition as a runnable agent, for the tools that run an agent outside a call (evals, red team, tests): pinned
and verified exactly as a call pins it."""
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from synapse.callstate.studiopin import pin_agents
from synapse.callstate.studiosnap import StudioSnapshot
from synapse.studio.activeset import ActiveSet, Locked, builtin_activeset
from synapse.studio.blocks.agent import AgentDef
from synapse.studio.blocks.common import sha256_of
from synapse.studio.seed import SEED_ROOT, seed_bodies
from synapse.workers import defined_agent


def seed_activeset(root: Path = SEED_ROOT) -> ActiveSet:
    """The built-in tools with every seed definition active at v001."""
    agents = {}
    for name, body in seed_bodies(root).items():
        a = AgentDef.model_validate(body)
        agents[name] = (Locked(name, "v001", sha256_of(a)), a)
    return replace(builtin_activeset(), agents=agents)


def seed_snapshot(root: Path = SEED_ROOT) -> StudioSnapshot:
    """What an in-process call-state pins the seed agents from, as a published bundle would serve them."""
    return StudioSnapshot.of(seed_activeset(root))


def load_agent(name: str, root: Path = SEED_ROOT) -> Callable[..., "defined_agent.DefinedAgent"]:
    """The constructor for the seed agent `name`, registered as this process's pinned agent."""
    a = seed_activeset(root)
    lock = a.agents[name][0]
    defined_agent.register(pin_agents({f"agent:{name}": {"version": lock.version, "sha256": lock.sha256}}, a))
    return defined_agent.maker(name)
