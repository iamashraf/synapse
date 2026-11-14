"""Call-state policy: one named function per rule. Each takes plain values and returns a refusal reason or None.

Piece 16 moved these unchanged into synapse.policy.calls; this module re-exports them."""
from synapse.policy.calls import action_refusal, handoff_refusal, joined_refusal, pending_refusal

__all__ = ["action_refusal", "handoff_refusal", "joined_refusal", "pending_refusal"]


def flow_refusal(step: dict | None, name: str, cat) -> str | None:
    """What the call's current flow step lets through. It only restricts: it runs after action_refusal, never instead
    of it, so a flow can never grant what policy refuses. `step` is flowstate.step_info; None (no flow) refuses."""
    if step is None:
        return "no flow"
    if step["type"] == "agent":
        allowed = frozenset().union(*(t.call_actions for n in step["tools"] if (t := cat.tool(n))))
    elif step["type"] == "confirm":
        allowed = t.call_actions if (t := cat.tool(step["action"])) else frozenset()
    elif step["type"] == "action":
        allowed = frozenset({step["action"]})
    else:
        allowed = frozenset()
    return None if name in allowed else "not in this step"


def flow_handoff_refusal(step: dict | None, to: str) -> str | None:
    """A handoff is possible only from an agent step that lists it."""
    return None if step and step["type"] == "agent" and to in step["handoffs"] else "not in this step"
