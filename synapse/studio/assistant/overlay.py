"""The live active set plus the drafts a chat has accepted, for validating the next proposal."""
from dataclasses import replace
from typing import Iterable, Mapping

from pydantic import ValidationError

from synapse.studio.activeset import ActiveSet, Locked
from synapse.studio.blocks.agent import AgentDef
from synapse.studio.blocks.common import version_sha
from synapse.studio.blocks.guardrail import GuardrailDef
from synapse.studio.blocks.policy import PolicyDef
from synapse.studio.blocks.template import TemplateDef
from synapse.studio.blocks.tool import ToolDef

DRAFT = "draft"
_PROMOTE_RANK = {kind: i for i, kind in enumerate(("tool", "guardrail", "policy", "template", "agent", "flow", "binding"))}
_KINDS = {"tool": ("tools", ToolDef), "guardrail": ("guardrails", GuardrailDef), "policy": ("policies", PolicyDef),
          "agent": ("agents", AgentDef), "template": ("templates", TemplateDef)}


def overlay_activeset(base: ActiveSet, drafts: Mapping[tuple[str, str], dict]) -> ActiveSet:
    """A draft shadows a live block of the same name; a body that fails its model is skipped."""
    fields = {attr: dict(getattr(base, attr)) for attr, _ in _KINDS.values()}
    for (kind, name), body in drafts.items():
        if kind not in _KINDS:
            continue
        attr, model = _KINDS[kind]
        try:
            fields[attr][name] = (Locked(name, DRAFT, version_sha(body)), model.model_validate(body))
        except ValidationError:
            continue
    return replace(base, **fields)


def draft_names(overlay: ActiveSet) -> frozenset[tuple[str, str]]:
    return frozenset((kind, name) for kind, (attr, _) in _KINDS.items()
                     for name, (lk, _) in getattr(overlay, attr).items() if lk.version == DRAFT)


def promote_order(items: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    return sorted(set(items), key=lambda it: (_PROMOTE_RANK.get(it[0], len(_PROMOTE_RANK)), it[1]))
