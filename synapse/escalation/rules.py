"""Routing rules: pure ranking of the agents for one queued escalation. No I/O; the desk applies the choice."""
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from .model import Escalation, Presence
from .presence import signed_in


@dataclass(frozen=True)
class Candidate:
    agent_id: str
    score: int
    reasons: tuple[str, ...]  # at most 3, each at most 40 characters
    skilled: bool


@dataclass(frozen=True)
class Choice:
    agent_id: str | None
    reason: str  # a registered audit reason


def _skill_reason(need: tuple[str, ...]) -> str:
    text = "has skill " + ",".join(need)
    return text if len(text) <= 40 else "has all needed skills"


def rank(esc: Escalation, agents: Sequence[Presence], open_calls: Mapping[str, int], now: float) -> list[Candidate]:
    """Eligible agents, best first: skill match, fewer open calls, longest idle (no stamp = longest), then name."""
    need = esc.snapshot.skills
    waited = now - esc.queued_at >= esc.snapshot.skill_fallback_s
    rows = []
    for a in agents:
        skilled = set(need) <= set(a.skills)
        if a.state != "ready" or not signed_in(a, now) or a.user in esc.declined_by or not (skilled or waited):
            continue
        opens = open_calls.get(a.user, 0)
        idle = a.last_idle_at or 0.0
        reasons = [_skill_reason(need)] if need and skilled else ["skill fallback"] if need else []
        reasons += [f"{opens} open calls", "idle longest" if a.last_idle_at is None else f"idle since {int(idle)}"]
        rows.append((not skilled, opens, idle, a.user, skilled, tuple(reasons[:3])))
    rows.sort(key=lambda r: r[:4])
    # Score only has to fall with the rank: skill 1000, open calls 100 each (capped at 9), then 0-99 by place.
    return [Candidate(user, (1000 if skilled else 0) - 100 * min(opens, 9) + max(0, 99 - i), reasons, skilled)
            for i, (_, opens, _, user, skilled, reasons) in enumerate(rows)]


def choose(esc: Escalation, agents: Sequence[Presence], open_calls: Mapping[str, int], now: float) -> Choice:
    ranked = rank(esc, agents, open_calls, now)
    if not ranked:
        return Choice(None, "route no agent")
    if not esc.snapshot.skills:
        return Choice(ranked[0].agent_id, "route no skill needed")
    return Choice(ranked[0].agent_id, "route skill match" if ranked[0].skilled else "route skill fallback")
