"""Policy blocks at call time: the active studio agent's pinned policies, run by the Decider after synapse.policy allows.

They can only turn an allow into a deny (blocks/policy.narrow). A built-in agent, or a call with no pinned studio agent,
has no policy blocks. A pinned policy that does not parse raises, and the Decider denies."""
from synapse.policy.model import Context, Decision
from synapse.studio.blocks.policy import NarrowFacts, PolicyDef, narrow


def narrow_pinned(d: Decision, ctx: Context) -> Decision:
    f = ctx.call
    if not d.allow or f is None or f.agents is None or not f.agents.is_studio(f.record.active):
        return d
    policies = [PolicyDef.model_validate(p) for p in f.agents.studio[f.record.active].get("policies", ())]
    return narrow(d, policies, NarrowFacts(f.record.tier, f.calls_by_action, ctx.wall, f.record.active, f.flow or ""))
