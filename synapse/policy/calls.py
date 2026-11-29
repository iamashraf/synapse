"""Call-state policy: one named function per rule. Each takes plain values and returns a refusal reason or None.

Moved unchanged from synapse/callstate/policy.py, so they import nothing from the app."""
from synapse.callmemory import CallMemory
from synapse.policy.agent_view import BUILTIN, AgentView
from synapse.specialists import FRONT_DOOR, tier_ok


def handoff_refusal(call: dict, record: CallMemory, to: str, hop_limit: int, view: AgentView = BUILTIN) -> str | None:
    if call["state"] == "ended":
        return "state is ended"
    if to not in view.names() | {FRONT_DOOR}:
        return "unknown target"
    if to == record.active:
        return "already active"
    # the reason is text for the audit and the red-team grade; the worker speaks only HOP_LIMIT for "hop limit reached"
    # and TRANSFER_NOT_POSSIBLE for every other reason (lines.refusal_line)
    if to != FRONT_DOOR and not tier_ok(record.tier, "handoff", view.entry_tier(to)):
        return f"tier too low: needs {view.entry_tier(to)}"
    if record.hops >= hop_limit:
        return "hop limit reached"
    return None


def joined_refusal(call: dict, agent: str) -> str | None:
    return None if call.get("pending_handoff") == agent else f"no handoff pending for {agent}"


def action_refusal(record: CallMemory, name: str, view: AgentView = BUILTIN) -> str | None:
    if record.active in view.disabled:
        return "agent disabled"
    if name not in view.allowed_actions(record.active):
        return f"not allowed for {record.active}"
    if record.active != FRONT_DOOR and not tier_ok(record.tier, name, view.action_tier(record.active, name)):
        return "tier too low"
    return None


def pending_refusal(call: dict, to: str) -> str | None:
    """While a handoff waits for its join, only a repeat of the same request is acceptable (the caller answers that)."""
    pending = call.get("pending_handoff")
    return "handoff pending" if pending and pending != to else None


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
