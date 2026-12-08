"""Is the active prompt of an agent gated for the model that will run it? Reads the prompt registry; never writes it."""
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from synapse.prompts.registry import gated_models, load_registry

if TYPE_CHECKING:
    from synapse.providers.registry import Providers

UNGATED_ENV = "SYNAPSE_UNGATED_AGENTS"  # env only: the config file has no such field and the compose file does not set it


@dataclass(frozen=True)
class GateStatus:
    gated: bool
    version: str
    model: str
    message: str

    @property
    def label(self) -> str:
        return f"{self.version} gated" if self.gated else f"{self.version} NOT GATED FOR {self.model}"


def ungated_agents(env) -> frozenset[str]:
    return frozenset(a.strip() for a in (env.get(UNGATED_ENV) or "").split(",") if a.strip())


def has_prompt(agent: str, providers: "Providers") -> bool:
    """A definition agent has no registry prompt: the studio's agent eval gates it. A broken registry still counts."""
    try:
        return agent in load_registry(providers.prompts_root, agent).agents
    except ValueError:
        return True


def gate_status(agent: str, entry_name: str, providers: "Providers", root: Path | None = None) -> GateStatus:
    model = providers.cfg.providers[entry_name].model
    root = root or providers.prompts_root
    try:
        entry = load_registry(root, agent).agents.get(agent)
    except ValueError as e:  # a stale or broken registry: the worker could not load the prompt either
        return GateStatus(False, "?", model, f"{agent}: the prompt registry is not usable: {e}")
    if entry is None:
        return GateStatus(False, "?", model, f"{agent}: not in the prompt registry")
    version = next((k for k, v in entry.versions.items() if v.state == "active"), None)
    if version is None:  # a candidate-only agent (the observers) is not served, so it is not gated
        return GateStatus(False, "?", model, f"{agent}: no active prompt version")
    if model in gated_models(entry.versions[version]):
        return GateStatus(True, version, model, f"{agent}: active prompt {version} is gated for model {model}")
    return GateStatus(False, version, model,
                      f"{agent}: active prompt {version} is NOT GATED FOR MODEL {model} (provider {entry_name}). "
                      f"Run: python -m synapse.evals.regate {agent} --provider {entry_name}")
