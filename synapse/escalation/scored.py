"""Scored routing: orders the agents the rules say are eligible by load, idle time and handle time on the queue.
Pure and offline. History is the finished escalation rows call-state already holds; no model, no new field."""
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from statistics import mean

from . import rules
from .model import Escalation, Presence
from .rules import Candidate, Choice

MIN_FINISHED = 20  # placeholder until demo calls produce outcomes
IDLE_CAP_S = 3600.0
HANDLE_REF_S = 300.0


@dataclass(frozen=True)
class Weights:
    load: float = 3.0
    idle: float = 1.0
    speed: float = 1.0


def _handle_times(history: Sequence[Escalation], qid: str) -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    for h in history:
        # Handled work = the call went live with that owner and ended there: not returned, not dropped while connecting.
        if h.state == "closed" and h.qid == qid and h.owner and h.live_at is not None and h.ended_at is not None:
            out.setdefault(h.owner, []).append(max(0.0, h.ended_at - h.live_at))  # clock skew
    return out


def _rank(esc, agents, open_calls, history, now, weights) -> tuple[list[Candidate], bool]:
    base = rules.rank(esc, agents, open_calls, now)
    times = _handle_times(history, esc.qid)
    if not base or any(len(times.get(c.agent_id, ())) < MIN_FINISHED for c in base):
        return base, False
    by_user = {a.user: a for a in agents}
    rows = []
    for c in base:
        idle = IDLE_CAP_S if by_user[c.agent_id].last_idle_at is None else min(now - by_user[c.agent_id].last_idle_at, IDLE_CAP_S)
        avg = mean(times[c.agent_id])
        total = (weights.load / (1 + open_calls.get(c.agent_id, 0)) + weights.idle * idle / IDLE_CAP_S
                 + weights.speed / (1 + avg / HANDLE_REF_S))
        rows.append((not c.skilled, -total, c.agent_id, c, f"avg {round(avg / 60)} min on this queue"))
    rows.sort(key=lambda r: r[:3])
    # Score only has to fall with the rank: skill 1000, then the weighted sum in hundredths (capped under 1000).
    return [Candidate(c.agent_id, (1000 if c.skilled else 0) + min(round(-neg * 100), 999), c.reasons[:-1] + (avg,), c.skilled)
            for _, neg, _, c, avg in rows], True


def rank(esc: Escalation, agents: Sequence[Presence], open_calls: Mapping[str, int], history: Sequence[Escalation],
         now: float, weights: Weights = Weights()) -> list[Candidate]:
    """Same agents as rules.rank. Skilled first, then weighted score; with under MIN_FINISHED rows per agent, the rules order."""
    return _rank(esc, agents, open_calls, history, now, weights)[0]


def choose(esc: Escalation, agents: Sequence[Presence], open_calls: Mapping[str, int], history: Sequence[Escalation],
          now: float, weights: Weights = Weights()) -> Choice:
    ranked, used = _rank(esc, agents, open_calls, history, now, weights)
    if not ranked:
        return Choice(None, "route no agent")
    why = rules.choose(esc, agents, open_calls, now).reason.removeprefix("route ")  # skill outcome, as rules records it
    return Choice(ranked[0].agent_id, f"route {'scored' if used else 'history short'} {why}")
