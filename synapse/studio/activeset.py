"""ActiveSet: the immutable view of every active block, with the catalogue and agent directory derived from it."""
import hashlib
from dataclasses import dataclass, field
from typing import Iterable, Mapping

from synapse.flow.catalogue import DEFAULT, Catalogue, Tool
from synapse.guard.floor import FLOOR_SHA256
from synapse.knowledge.passages import DOMAIN_TAGS
from synapse.studio import catalogue
from synapse.studio.blocks.agent import AgentDef, Directory
from synapse.studio.blocks.common import canonical_json, sha256_of
from synapse.studio.blocks.guardrail import GuardrailDef
from synapse.studio.blocks.policy import PolicyDef
from synapse.studio.blocks.sensitivity import SensitivityDef
from synapse.studio.blocks.template import TemplateDef
from synapse.studio.blocks.tool import ToolDef, builtin_tooldefs, impl_of, spec_of
from synapse.studio.packs import PACKS_SHA256


@dataclass(frozen=True)
class Locked:
    name: str
    version: str
    sha256: str


@dataclass(frozen=True)
class ActiveSet:
    tools: Mapping[str, tuple[Locked, ToolDef]]
    guardrails: Mapping[str, tuple[Locked, GuardrailDef]]
    policies: Mapping[str, tuple[Locked, PolicyDef]]
    agents: Mapping[str, tuple[Locked, AgentDef]]
    templates: Mapping[str, tuple[Locked, TemplateDef]]
    catalogue_sha256: str
    floor_sha256: str
    packs_sha256: str
    # Knowledge tags are not blocks: the closed set in code validates an agent's references.
    tags: frozenset[str] = field(default=DOMAIN_TAGS)
    unevaluated: frozenset[str] = frozenset()  # agents live without a passed model eval
    sensitivity: tuple[Locked, SensitivityDef] | None = None  # the one active caller-data policy; None: the code default

    @property
    def sha256(self) -> str:
        kinds = ("tools", "guardrails", "policies", "agents", "templates")
        body = {k: {n: [lk.name, lk.version, lk.sha256] for n, (lk, _) in sorted(getattr(self, k).items())} for k in kinds}
        body |= {"catalogue": self.catalogue_sha256, "floor": self.floor_sha256, "packs": self.packs_sha256,
                 "tags": sorted(self.tags)}
        if self.sensitivity is not None:  # absent when none is active, so a set without one keeps its sha
            lk = self.sensitivity[0]
            body["sensitivity"] = [lk.version, lk.sha256]
        return hashlib.sha256(canonical_json(body)).hexdigest()

    def directory(self) -> Directory:
        return Directory(tools={n: td for n, (_, td) in self.tools.items()}, guardrails=set(self.guardrails),
                         policies=set(self.policies), policy_scopes={n: pd.scope.agents for n, (_, pd) in self.policies.items()}, agents={n: a for n, (_, a) in self.agents.items()},
                         tags=set(self.tags), queues=None)

    def to_flow_catalogue(self) -> Catalogue:
        tools = []
        for name, (_, td) in self.tools.items():
            granting = frozenset(n for n, (_, a) in self.agents.items() if name in a.grants)
            tools.append(Tool(name, granting, impl_of(td).call_actions, searches=td.impl == "search_knowledge",
                              writes=bool((h := spec_of(td)) and h.writes)))
        runnable = frozenset().union(*(impl_of(td).call_actions for _, td in self.tools.values()
                                       if impl_of(td).kind == "lookup")) & DEFAULT.runnable_actions
        # State-changing step actions (freeze_card): flow validate still demands a confirmed yes before the step,
        # and call-state still applies the tier and confirmed_in_window rules when it runs
        present = frozenset().union(*(impl_of(td).call_actions for _, td in self.tools.values()))
        runnable |= DEFAULT.runnable_actions & present
        return Catalogue(tools=tuple(tools), line_ids=DEFAULT.line_ids, runnable_actions=runnable, built=DEFAULT.built,
                         agents=frozenset(self.agents))

    def agent_names(self) -> frozenset[str]:
        return frozenset(self.agents)

    def lock(self, agent_names: Iterable[str]) -> dict[str, Locked]:
        """The agents plus their tools, guardrails and policies, keyed `<kind>:<name>`."""
        out: dict[str, Locked] = {}
        for n in agent_names:
            if n not in self.agents:
                raise ValueError(f"{n}: not an active studio agent")
            lk, a = self.agents[n]
            out[f"agent:{n}"] = lk
            out |= {f"tool:{g}": self.tools[g][0] for g in a.grants}
            if a.guardrail:
                out[f"guardrail:{a.guardrail}"] = self.guardrails[a.guardrail][0]
            out |= {f"policy:{p}": self.policies[p][0] for p in a.policies}
        return out


def builtin_activeset() -> ActiveSet:
    """Built-in ToolDefs only, no agents: for tests and for call-state when no bundle exists."""
    return ActiveSet(tools={n: (Locked(n, "v000", sha256_of(td)), td) for n, td in builtin_tooldefs().items()},
                     guardrails={}, policies={}, agents={}, templates={}, catalogue_sha256=catalogue.CATALOGUE_SHA,
                     floor_sha256=FLOOR_SHA256, packs_sha256=PACKS_SHA256)
