"""One read for the supervisor wall's team, queue and alert screens: who is where, who waits, what needs attention.

Ids, codes, names and counts only. Caller text never enters: a waiting caller is shown by a call reference, not a number.
"""
import hashlib
from datetime import datetime, timezone

from synapse.callstate.ctx import Ctx
from synapse.escalation import presence as pres
from synapse.escalation.engine import EscalationEngine

MAX_ALERTS = 50
OBSERVER_ALERTS = {("sentiment", "frustrated"), ("sentiment", "angry"), ("sentiment", "distressed"), ("quality", "weak")}  # (signal, value) -> an alert
LOCK_REASONS = {"account_locked": "policy_block", "guard_flag": "injection_suspected"}
WAITING = ("queued", "offered")
_TAG = str.maketrans("0123456789", "GHJKLMNPQR")  # no digit run ever leaves: the one masker would withhold it


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _id(eid: str, what: str) -> str:
    return hashlib.sha256(f"{eid}.{what}".encode()).hexdigest()[:32]  # stable for the same alert, 32 hex like every other id on the wire


def _label(call_id: str) -> str:
    # shortcut: call-state holds no caller number, so a call reference stands in for "ending 6042"; upgrade with a number source
    return "Call ref " + call_id[-4:].upper().translate(_TAG)


def _line(ctx: Ctx, call_id: str) -> str:
    try:
        flow = ctx.fresh(call_id).get("flow")
    except Exception:  # a call that is gone or unreadable: the row still shows
        flow = None
    return flow["line"] if flow else "Unknown line"


def _presence(p, now: float, busy: dict[str, str]) -> tuple[str, str | None]:
    """The wire presence and call id. reserved (an offer is ringing) reads as on_call; a stale heartbeat reads as offline."""
    if p.state in ("reserved", "on_call"):
        return "on_call", busy.get(p.user)
    if not pres.signed_in(p, now):
        return "offline", None
    return p.state, None


def view(ctx: Ctx, eng: EscalationEngine) -> dict:
    with eng.lock:
        now, open_, people, queues = eng.clock(), eng.store.all_open(), eng.store.all_presence(), eng.store.queues()
    names = {q.qid: q.name for q in queues}
    busy = {(e.owner if e.state in ("connecting", "live") else e.offered_to): e.call_id
            for e in open_ if e.state in ("connecting", "live", "offered") and (e.owner or e.offered_to)}
    waiting = [e for e in open_ if e.state in WAITING]
    members = []
    for p in people:
        state, call_id = _presence(p, now, busy)
        members.append({"id": p.user, "name": p.display_name or p.user, "presence": state, "since": _iso(p.since), "call_id": call_id})
    counts = []
    for q in queues:
        w = [e for e in waiting if e.qid == q.qid and e.state == "queued"]
        counts.append({"id": q.qid, "name": q.name, "waiting": len(w), "target_seconds": q.sl_target_s,
                       "oldest_wait_seconds": int(max((now - e.queued_at for e in w), default=0))})
    alerts = []
    for e in waiting:
        label, line = _label(e.call_id), None
        if e.state == "queued" and now - e.queued_at > e.snapshot.sl_target_s:
            line = _line(ctx, e.call_id)
            alerts.append({"id": _id(e.eid, "wait"), "kind": "long_wait", "call_id": e.call_id, "caller_label": label, "line": line,
                           "detail_code": "waited_for_person", "raised_at": _iso(e.queued_at + e.snapshot.sl_target_s),
                           "waited_seconds": int(now - e.queued_at)})
        if e.reason in LOCK_REASONS:
            alerts.append({"id": _id(e.eid, "lock"), "kind": "guard_lock", "call_id": e.call_id, "caller_label": label,
                           "line": line or _line(ctx, e.call_id), "detail_code": LOCK_REASONS[e.reason],
                           "raised_at": _iso(e.queued_at), "waited_seconds": None})
    live = {c["id"] for c in ctx.fresh_all() if c["state"] != "ended"}
    for call_id, name, value, at in ctx.store.latest_signals():  # the observer's newest signal per call and name
        if call_id in live and (name, value) in OBSERVER_ALERTS:
            kind = "observer_weak_quality" if name == "quality" else "observer_frustrated"
            alerts.append({"id": _id(call_id, kind), "kind": kind, "call_id": call_id, "caller_label": _label(call_id),
                           "line": _line(ctx, call_id), "detail_code": value, "raised_at": at, "waited_seconds": None})
    for call_id, name, _value, at in ctx.store.latest_interventions():  # an observer flag: one alert per call until it ends
        if call_id in live and name == "flag":
            alerts.append({"id": _id(call_id, "observer_flag"), "kind": "observer_flag", "call_id": call_id, "caller_label": _label(call_id),
                           "line": _line(ctx, call_id), "detail_code": "flag", "raised_at": at, "waited_seconds": None})
    alerts.sort(key=lambda a: a["raised_at"], reverse=True)
    return {"server_time": _iso(now), "members": members, "queues": counts,
            "waiting": [{"id": _id(e.eid, "wait"), "call_id": e.call_id, "caller_label": _label(e.call_id), "reason": e.reason,
                         "queue_name": names.get(e.qid, e.qid), "offered_to": e.offered_to, "since": _iso(e.queued_at)} for e in waiting],
            "alerts": alerts[:MAX_ALERTS], "truncated": len(alerts) > MAX_ALERTS}
