"""Studio agents pinned on a call.

A studio flow locks each studio agent it names (`agent:<name>` plus its tools). When the bundle is loaded, every such
agent is copied out of the verified bundle into a plain record: its definition, its tool bodies, the sha256 of the prompt
the composer makes from them, the call-state actions its grants allow and the tier each needs. The record is pinned on the
call with the flow, so a later bundle never changes a call in progress. Call-state's policy reads only this record for a
studio agent (AgentView); the worker rebuilds the prompt and must get the same sha256 or it refuses the agent."""
import logging
import re
from collections.abc import Mapping
from dataclasses import replace

from synapse import tiers
from synapse.guard.sensitivity_baseline import SENSITIVITY_BASELINE_SHA
from synapse.guard.vocab import Vocab, compile_vocab
from synapse.studio.activeset import ActiveSet, Locked
from synapse.studio.blocks.agent import AgentDef
from synapse.studio.blocks.common import sha256_of
from synapse.studio.blocks.tool import impl_of
from synapse.studio.compose import compose_studio


log = logging.getLogger(__name__)


class PinError(Exception):
    pass


def call_vocab(call: Mapping) -> Vocab | None:
    """The words of the caller-data policy pinned on the call (its active agent's pin first; one bundle pins them all), for the
    masks call-state applies to the call's own text. None: the code default, also for a pinned policy that does not compile
    (logged): never less than the default."""
    pins = ((call.get("flow") or {}).get("studio") or {}).get("agents") or {}
    active = getattr(call.get("record"), "active", None)
    policy = next((p for n in sorted(pins, key=lambda n: n != active) if (p := (pins[n].get("sensitivity") or {}).get("policy"))), None)
    if policy is None:
        return None
    try:
        return compile_vocab(policy)
    except (KeyError, TypeError, ValueError, AttributeError, re.error) as e:
        log.error("call %s: the pinned sensitivity policy does not compile (%s): masking with the default", call.get("id"), type(e).__name__)
        return None


def pin_one(name: str, version: str, a: AgentDef, aset: ActiveSet) -> dict:
    """The record of one definition against `aset`, live or not: how a candidate is evaluated."""
    lock = Locked(name, version, sha256_of(a))
    aset = replace(aset, agents={**aset.agents, name: (lock, a)}, unevaluated=aset.unevaluated - {name})
    return pin_agents({f"agent:{name}": {"version": version, "sha256": lock.sha256}}, aset)[name]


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
        need: dict[str, str] = {}
        voiced: set[str] = set()  # block actions that follow the voice table: only these may lower the entry tier
        for td in tools.values():
            impl = impl_of(td)
            for action in impl.call_actions:
                # while the voice block is on, a block action takes the table's lower tier only where the tool block says so
                block = tiers.voice_block() and action in tiers.BLOCK and td.config.voice_table
                if block:
                    voiced.add(action)
                tier = tiers.min_tier(action) if block else tiers.action_tier(action, td.config.min_tier)
                need[action] = tiers.stricter(tier, need.get(action, "unverified"))
        out[name] = {"version": lk.version, "sha256": lk.sha256, "definition": a.model_dump(mode="json"),
                     "tools": {g: td.model_dump(mode="json") for g, td in tools.items()},
                     # the bodies, not the names: a later bundle never changes a call in progress (KeyError: line dropped)
                     "guardrail": aset.guardrails[a.guardrail][1].model_dump(mode="json") if a.guardrail else None,
                     "policies": [aset.policies[p][1].model_dump(mode="json") for p in a.policies],
                     "tool_versions": {g: aset.tools[g][0].version for g in a.grants},  # tool-check matches the worker's
                     "system_sha256": compose_studio(a, tools).system_sha256,
                     "entry_tier": tiers.entry_tier(a.entry_tier, voiced), "action_tiers": dict(sorted(need.items())),
                     "catalogue_sha256": aset.catalogue_sha256, "floor_sha256": aset.floor_sha256,
                     "packs_sha256": aset.packs_sha256,
                     "model_eval": "not_passed" if name in aset.unevaluated else "passed",
                     # the one caller-data policy, as it was when the call took the agent; the worker must hold the same baseline
                     "sensitivity": {"version": aset.sensitivity[0].version if aset.sensitivity else "",
                                     "sha256": aset.sensitivity[0].sha256 if aset.sensitivity else "",
                                     "policy": aset.sensitivity[1].model_dump(mode="json") if aset.sensitivity else None,
                                     "baseline_sha256": SENSITIVITY_BASELINE_SHA}}
    return out
