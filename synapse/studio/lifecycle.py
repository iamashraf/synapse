"""Allowed state transitions and the risk class of a change. Pure: no store, no clock."""
from collections.abc import Mapping
from typing import Literal

from synapse.specialists import TIERS
from synapse.studio.blocks.common import canonical_json

# (from_state, to_state) -> the operations that make that move
ALLOWED: Mapping[tuple[str, str], tuple[str, ...]] = {
    ("candidate", "active"): ("activate",),
    ("candidate", "rejected"): ("reject",),
    ("active", "retired"): ("supersede", "retire"),
}
R0_OPS = frozenset({"retire", "disable", "unbind"})
OPS = (*(op for ops in ALLOWED.values() for op in ops), "disable", "bind", "rebind", "unbind",
       "gate", "promote_test", "rollback")  # history rows that move no state (rollback starts a candidate, as submit does)
Risk = Literal["R0", "R1"]
_AGENT_FIELDS = ("grants", "knowledge_tags", "entry_tier", "guardrail", "policies")
_GATES = ("state_changing", "all_actions", "every_turn")  # weakest first
_SCREENS = ("standard", "strict")


def can(from_state: str, to_state: str) -> bool:
    return (from_state, to_state) in ALLOWED


def _rank(order: tuple[str, ...], value) -> int:
    return order.index(value) if value in order else -1  # unknown ranks below all: a change to or from it is "looser"


def _tool_loosened(p: dict, b: dict) -> bool:
    if p.get("impl") != b.get("impl"):
        return True
    if _rank(TIERS, b.get("min_tier")) < _rank(TIERS, p.get("min_tier")):
        return True
    old, new = p.get("max_calls"), b.get("max_calls")  # None means no limit
    if old == new:
        return False
    if not all(isinstance(n, int) and not isinstance(n, bool) for n in (old, new)):
        return new is None or old is not None  # anything unreadable counts as a rise
    return new > old


def _set(items) -> set[str]:
    return {x if isinstance(x, str) else canonical_json(x).decode() for x in items or ()}


def _guardrail_loosened(p: dict, b: dict) -> bool:
    if _rank(_SCREENS, b.get("screen")) < _rank(_SCREENS, p.get("screen")):
        return True
    if _rank(_GATES, b.get("verdict_gate")) < _rank(_GATES, p.get("verdict_gate")):
        return True
    if any(not _set(p.get(f)) <= _set(b.get(f)) for f in ("extra_masks", "blocked_topics", "escalate_on")):
        return True
    old, new = p.get("max_reply_sentences"), b.get("max_reply_sentences")
    if old == new:
        return False
    return not (isinstance(old, int) and isinstance(new, int)) or new > old


def risk_of(kind: str, parent: dict | None, body: dict, *, op: str = "activate") -> Risk:
    if op in R0_OPS:
        return "R0"
    if op in ("bind", "rebind"):
        return "R1"
    if kind in ("agent", "flow") and parent is None:
        return "R1"
    if parent is None:
        return "R0"
    if kind == "agent":
        return "R1" if any(parent.get(f) != body.get(f) for f in _AGENT_FIELDS) else "R0"
    if kind == "tool":
        return "R1" if _tool_loosened(parent, body) else "R0"
    if kind == "guardrail":
        return "R1" if _guardrail_loosened(parent, body) else "R0"
    if kind == "policy":
        return "R0" if _set(parent.get("constraints")) <= _set(body.get("constraints")) else "R1"
    if kind == "flow":
        return "R1" if any(parent.get(f) != body.get(f) for f in ("steps", "start", "locks")) else "R0"
    return "R0"  # template (stores nothing a call runs) and binding with a non-bind op
