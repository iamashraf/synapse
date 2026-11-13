"""Call-state policy: one named function per rule. Each takes plain values and returns a refusal reason or None.

Piece 16 moves these unchanged, so they import nothing from the app."""
from synapse.callmemory import CallMemory
from synapse.specialists import FRONT_DOOR, allowed_actions, get, meets_tier, names


def handoff_refusal(call: dict, record: CallMemory, to: str, hop_limit: int) -> str | None:
    if call["state"] == "ended":
        return "state is ended"
    if to not in names() | {FRONT_DOOR}:
        return "unknown target"
    if to == record.active:
        return "already active"
    if to != FRONT_DOOR and not meets_tier(record.tier, get(to).tier):
        return f"tier too low: needs {get(to).tier}"
    if record.hops >= hop_limit:
        return "hop limit reached"
    return None


def joined_refusal(call: dict, agent: str) -> str | None:
    return None if call.get("pending_handoff") == agent else f"no handoff pending for {agent}"


def action_refusal(record: CallMemory, name: str) -> str | None:
    if name not in allowed_actions(record.active):
        return f"not allowed for {record.active}"
    if record.active != FRONT_DOOR and not meets_tier(record.tier, get(record.active).tier):
        return "tier too low"
    return None


def pending_refusal(call: dict, to: str) -> str | None:
    """While a handoff waits for its join, only a repeat of the same request is acceptable (the caller answers that)."""
    pending = call.get("pending_handoff")
    return "handoff pending" if pending and pending != to else None
