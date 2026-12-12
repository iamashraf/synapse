"""What the console's definition form is built from: the kind's JSON schema, the values the code tables allow, and a
starting body. Flows (canvas) and bindings (Phone numbers) have their own editors."""
from collections import Counter

from synapse import tiers
from synapse.guard import floor
from synapse.guard.profile import OFFERED_ESCALATIONS
from synapse.providers.roles import agent_model_roles
from synapse.studio import catalogue
from synapse.studio.activeset import ActiveSet
from synapse.studio.blocks import policy
from synapse.guard.vocab import default_policy
from synapse.studio.blocks.sensitivity import SensitivityDef
from synapse.studio.blocks.agent import AgentDef
from synapse.studio.blocks.guardrail import GuardrailDef
from synapse.studio.blocks.template import TemplateDef
from synapse.studio.blocks.tool import ToolDef, impl_of, spec_of

MODELS = {"tool": ToolDef, "guardrail": GuardrailDef, "policy": policy.PolicyDef, "template": TemplateDef, "agent": AgentDef, "sensitivity": SensitivityDef}


def _plain(values) -> list[dict]:
    return [{"value": v} for v in sorted(values)]


def _agent(name: str, a: ActiveSet) -> tuple[dict, dict]:
    titles = Counter(td.title for _, td in a.tools.values())
    tools = [{"value": n, "label": td.title if titles[td.title] == 1 else f"{td.title} ({n})", "tier": td.config.min_tier, "state_changing": impl_of(td).state_changing or bool((h := spec_of(td)) and h.writes)}
             for n, (_, td) in sorted(a.tools.items())]
    choices = {"grants": tools, "knowledge_tags": _plain(a.tags), "guardrail": _plain(a.guardrails),
               "policies": _plain(a.policies), "model_role": _plain(agent_model_roles(name))}
    template = {"title": "", "purpose": "", "prompt": {"role": "", "style": "", "tool_notes": {}}, "grants": [],
                "policies": [], "knowledge_tags": [], "entry_tier": tiers.TIERS[-1], "limits": {"max_turns": 20},
                "routing": None, "voice": {"speed": 1.0}, "turn": {"min_delay_s": 0.4, "interruptions": True}, "model_role": "voice",
                "scenarios": []}
    return choices, template


def _tool(name: str) -> tuple[dict, dict]:
    """A name that is not a built-in's starts as an http tool, whose impl is that name."""
    impls = [{"value": i.id, "label": i.title} for i in catalogue.IMPLS]
    if catalogue.get(name):
        return {"impl": impls}, {}
    template = {"impl": name, "backend": "http", "title": "", "config": {"min_tier": "voice_verified", "max_calls": 3},
                "http": {"app": "crm", "method": "GET", "path": "", "params": [], "result": [], "read_back": "", "timeout": 2.0}}
    return {"impl": [{"value": name, "label": "This tool (HTTP)"}, *impls]}, template


def form(kind: str, name: str, active: ActiveSet) -> dict | None:
    model = MODELS.get(kind)
    if model is None:
        return None
    choices, template = {}, {}
    if kind == "agent":
        choices, template = _agent(name, active)
    elif kind == "tool":
        choices, template = _tool(name)
    elif kind == "guardrail":
        choices = {"extra_masks": _plain(floor.MASK_LIBRARY), "blocked_topics": _plain(floor.TOPICS),
                   "refusal": _plain(floor.REFUSALS), "escalate_on": _plain(OFFERED_ESCALATIONS)}
        template = {"extra_masks": [], "blocked_topics": [], "escalate_on": [], "knowledge": {"citations": "required", "max_passages": 3}}
    elif kind == "policy":
        choices = {"constraints.action": _plain(x for x in policy.ACTIONS if x.startswith(policy._NARROWABLE)),
                   "scope.agents": _plain(active.agents)}
        template = {"scope": {"agents": [], "flows": []}, "constraints": []}
    elif kind == "sensitivity":
        template = default_policy()
    return {"schema": model.model_json_schema(), "choices": choices, "template": {"name": name, **template}}
