"""Router: pure choice of (eid, user) offers. The engine applies them (R4)."""
from collections.abc import Mapping, Sequence
from dataclasses import replace

from . import rules, scored
from .model import Escalation, Presence, Queue
from .presence import reachable


def pick_offers(queued: Sequence[Escalation], agents: Sequence[Presence], queues: Mapping[str, Queue],
                now: float, *, fallback_s: float, any_queue: bool = False) -> list[tuple[str, str]]:
    """any_queue: a call whose queue has no free skilled agent goes to any free agent at once, not after fallback_s."""
    def qprio(e: Escalation) -> int:
        q = queues.get(e.qid)
        return q.priority if q else 0

    # Hours are not re-checked: R2 decided them at creation.
    free = sorted((a for a in agents if a.state == "ready" and reachable(a, now)),
                  key=lambda a: (a.last_idle_at or 0.0, a.user))
    todo = sorted((e for e in queued if e.state == "queued" and e.offered_to is None),
                  key=lambda e: (e.priority != "high", -qprio(e), e.queued_at, e.eid))
    offers = []
    for e in todo:
        q = queues.get(e.qid)
        need = set(q.skills) if q else set()
        waited = now - e.queued_at >= fallback_s
        ok = [a for a in free if a.user not in e.declined_by]
        pick = next((a for a in ok if waited or need <= set(a.skills)), None)
        if pick is None and any_queue:
            pick = next(iter(ok), None)
        if pick is not None:
            offers.append((e.eid, pick.user))
            free.remove(pick)
    return offers


def pick_routed(queued: Sequence[Escalation], agents: Sequence[Presence], queues: Mapping[str, Queue],
                open_calls: Mapping[str, int], history: Mapping[str, Sequence[Escalation]], now: float, *,
                use_scored: bool, any_queue: bool = False) -> list[tuple[str, str, str]]:
    """(eid, user, audit reason) per offer: same call order as pick_offers, agent by rules, or scored when asked.
    any_queue: the skill fallback starts at once; rules rank the skilled first, so a free skilled agent still wins."""
    qprio = lambda e: q.priority if (q := queues.get(e.qid)) else 0
    pool = list(agents)
    todo = sorted((e for e in queued if e.state == "queued" and e.offered_to is None),
                  key=lambda e: (e.priority != "high", -qprio(e), e.queued_at, e.eid))
    offers = []
    for e in todo:
        if any_queue:
            e = replace(e, snapshot=replace(e.snapshot, skill_fallback_s=0))
        c = (scored.choose(e, pool, open_calls, history.get(e.qid, ()), now) if use_scored
             else rules.choose(e, pool, open_calls, now))
        if c.agent_id:
            offers.append((e.eid, c.agent_id, c.reason))
            pool = [a for a in pool if a.user != c.agent_id]
    return offers
