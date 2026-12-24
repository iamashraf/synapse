"""Allowed state transitions and the risk class of a change. Pure: no store, no clock."""
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from synapse.guard.vocab import default_policy
from synapse.tiers import TIERS
from synapse.studio.blocks.common import canonical_json

ALLOWED: Mapping[tuple[str, str], tuple[str, ...]] = {
    ("candidate", "active"): ("activate",),
    ("candidate", "rejected"): ("reject",),
    ("active", "retired"): ("supersede", "retire"),
}
R0_OPS = frozenset({"retire", "disable", "unbind"})
OPS = (*(op for ops in ALLOWED.values() for op in ops), "disable", "bind", "rebind", "unbind",
       "gate", "promote_test", "promote_canary", "rollback", "propose")  # history rows that move no state (rollback starts a candidate, as submit does)
Risk = Literal["R0", "R1"]
RISK_TABLE_PATH = Path(__file__).with_name("risk_table.json")
_AGENT_FIELDS = ("grants", "knowledge_tags", "entry_tier", "guardrail", "policies")
_GATES = ("state_changing", "all_actions", "every_turn")  # weakest first
_SCREENS = ("standard", "strict")


def can(from_state: str, to_state: str) -> bool:
    return (from_state, to_state) in ALLOWED


def _rank(order: tuple[str, ...], value) -> int:
    return order.index(value) if value in order else -1  # unknown ranks below all: a change to or from it is "looser"


def _tool_loosened(p: dict, b: dict) -> bool:
    if any(p.get(k) != b.get(k) for k in ("impl", "backend", "http", "sql", "system", "mcp")):
        return True
    if _rank(TIERS, b.get("min_tier")) < _rank(TIERS, p.get("min_tier")):
        return True
    old, new = p.get("max_calls"), b.get("max_calls")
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


def sensitivity_loosened(p: dict, b: dict) -> bool:
    """A loosening lets more through: fewer cue or id words, more date-context words (a year after them reads as a date), a
    longer minimum withheld run (min_digits) or a shorter window, a class added or widened (more labels, a wider shape, a new prefix)."""
    if any(not _set(p.get(f)) <= _set(b.get(f)) for f in ("cues", "card_cues", "id_words")) or not _set(b.get("date_context")) <= _set(p.get("date_context")):
        return True
    if (b.get("min_digits") or 0) > (p.get("min_digits") or 0):  # runs shorter than this are not withheld: raising it hides less
        return True
    if any((b.get("cue_window") or {}).get(k, 0) < v for k, v in (p.get("cue_window") or {}).items()):
        return True
    old = {c.get("id"): c for c in p.get("classes") or ()}
    for c in b.get("classes") or ():
        o = old.get(c.get("id"))
        if o is None:
            if c.get("model_view") != "mask" or c.get("speak_issued"):
                return True
            continue
        shape, oshape = c.get("shape") or {}, o.get("shape") or {}
        lo, hi = shape.get("digits") or (0, 0)
        olo, ohi = oshape.get("digits") or (0, 0)
        if (c.get("model_view") != o.get("model_view") and c.get("model_view") != "mask") or not set(c.get("labels") or ()) <= set(o.get("labels") or ()):
            return True
        if c.get("speak_issued") and not o.get("speak_issued"):  # a class that now lets a system id be spoken
            return True
        if shape.get("prefix") != oshape.get("prefix") or lo < olo or hi > ohi:
            return True
    return False


def _table() -> dict[str, str]:
    """The risk class per change type (risk_table.json), read on each call so an edit applies without a restart. Anything
    unreadable or not R0/R1 counts as R1. The class only labels a change on the diff ("Raises risk"); nobody else must approve it."""
    try:
        t = json.loads(RISK_TABLE_PATH.read_text())
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in t.items() if v in ("R0", "R1")} if isinstance(t, dict) else {}


def risk_of_change(change: str) -> Risk:
    return _table().get(change, "R1")


def risk_of(kind: str, parent: dict | None, body: dict, *, op: str = "activate") -> Risk:
    """Code decides whether a change is new, an edit of a gated field or none; the table decides how risky that type is."""
    if op in R0_OPS:
        return "R0"
    if op in ("bind", "rebind"):
        return risk_of_change(f"binding.{op}")
    if kind in ("agent", "flow") and parent is None:
        return risk_of_change(f"{kind}.new")
    if parent is None and kind == "sensitivity":
        parent = default_policy()  # the first version loosens whatever it drops from the code's default
    if parent is None:
        return "R0"
    if kind == "agent":
        changed = any(parent.get(f) != body.get(f) for f in _AGENT_FIELDS)
    elif kind == "tool":
        changed = _tool_loosened(parent, body)
    elif kind == "guardrail":
        changed = _guardrail_loosened(parent, body)
    elif kind == "policy":
        changed = not _set(parent.get("constraints")) <= _set(body.get("constraints"))
    elif kind == "flow":
        changed = any(parent.get(f) != body.get(f) for f in ("steps", "start", "locks"))
    elif kind == "sensitivity":
        changed = sensitivity_loosened(parent, body)
    else:
        return "R0"  # template (stores nothing a call runs) and binding with a non-bind op
    return risk_of_change(f"{kind}.edit") if changed else "R0"
