"""Policy blocks at call time: the active studio agent's pinned policies, run by the Decider after synapse.policy allows.

They can only turn an allow into a deny (blocks/policy.narrow). A call with no pinned agent has no policy blocks. A pinned policy that does not parse raises, and the Decider denies."""
import logging

from synapse.policy.model import Context, Decision
from synapse.studio.blocks.policy import NarrowFacts, PolicyDef, narrow

log = logging.getLogger(__name__)


def narrow_pinned(d: Decision, ctx: Context) -> Decision:
    f = ctx.call
    if not d.allow or f is None or f.agents is None or f.record.active not in f.agents.studio:
        return d
    policies = [PolicyDef.model_validate(p) for p in f.agents.studio[f.record.active].get("policies", ())]
    live = [p for p in policies if not p.scope.agents or any(a in f.agents.studio for a in p.scope.agents)]
    for p in policies:  # a scope naming no active agent narrows nothing: say so, never silently
        if p not in live:
            log.warning("policy %s dropped: scope.agents %s resolve to no active agent", p.name, p.scope.agents)
    return narrow(d, live, NarrowFacts(f.record.tier, f.calls_by_action, ctx.wall, f.record.active, f.flow or ""))
