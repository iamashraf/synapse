"""One read for the supervisor wall's team, queue and alert screens: who is where, who waits, what needs attention.

Ids, codes, names and counts only. Caller text never enters: a waiting caller is shown by a call reference, not a number.
"""
import hashlib
import re

from synapse.versioned import iso_z
from synapse.callstate.ctx import Ctx
from synapse.errlog import warn_limited
from synapse.escalation import presence as pres
from synapse.escalation.engine import EscalationEngine

MAX_ALERTS = 50
OBSERVER_ALERTS = {("sentiment", "frustrated"), ("sentiment", "angry"), ("sentiment", "distressed"), ("quality", "weak")}  # (signal, value) -> an alert
LOCK_REASONS = {"account_locked": "policy_block", "guard_flag": "injection_suspected"}
AGENT = re.compile(r"[a-z][a-z_]{0,31}")  # the console's alert agent field
WAITING = ("queued", "offered")
ABANDONED_S = 3600  # an abandoned call shows on the Queue page and in Alerts for this long
_TAG = str.maketrans("0123456789", "GHJKLMNPQR")  # no digit run ever leaves: the one masker would withhold it


def _id(eid: str, what: str) -> str:
    return hashlib.sha256(f"{eid}.{what}".encode()).hexdigest()[:32]  # stable for the same alert, 32 hex like every other id on the wire


def _label(call_id: str) -> str:
    # shortcut: call-state holds no caller number, so a call reference stands in for "ending 6042"; upgrade with a number source
    return "Call ref " + call_id[-4:].upper().translate(_TAG)


def _line(ctx: Ctx, call_id: str) -> str:
    try:
        flow = ctx.fresh(call_id).get("flow")
    except Exception as e:  # a call that is gone or unreadable: the row still shows
        warn_limited("staff monitor call line", e)
        flow = None
    return flow["line"] if flow else "Unknown line"


def _presence(p, now: float, busy: dict[str, str]) -> tuple[str, str | None]:
    """The wire presence and call id. reserved (an offer is ringing) reads as on_call; a stale heartbeat reads as offline."""
    if p.state in ("reserved", "on_call"):
        return "on_call", busy.get(p.user)
    if not pres.signed_in(p, now):
        return "offline", None
    return p.state, None


def _window(rows, now: float, today: bool) -> dict | None:
    """The team tiles for escalations queued in one window. None when nothing was offered: no data, never zeros.

    Service level counts a wait once it is decided: answered, ended unanswered, or still waiting past the row's own target.
    Desk-wide, like the queue rows: an unanswered wait has no owner to scope it by. A transfer is its own offer."""
    if not rows:
        return None
    answered = [e for e in rows if e.accepted_at is not None]
    decided = [e for e in rows if e.accepted_at is not None or e.state not in WAITING or now - e.queued_at > e.snapshot.sl_target_s]
    met = sum(1 for e in answered if e.accepted_at - e.queued_at <= e.snapshot.sl_target_s)
    # shortcut: handle time is live time only (live to end); the row keeps no wrap-up end, add one to count wrap-up
    handled = [e.ended_at - e.live_at for e in rows if e.live_at is not None and e.ended_at is not None]
    return {"service_level": round(met / len(decided), 4) if decided else None,
            "asa_seconds": round(sum(e.accepted_at - e.queued_at for e in answered) / len(answered)) if answered else None,
            "handle_seconds": round(sum(handled) / len(handled)) if today and handled else None,
            "returned_to_ai": sum(1 for e in rows if e.state == "returned" and e.accepted_at is None) if today else None,
            # shortcut: escalation and containment rates need ended-call counts and consults do not exist yet; null (no data) until they do
            "escalation_rate": None, "containment_rate": None, "consults": None}


def day_start(now: float) -> float:
    """UTC midnight; queues carry a tz but the desk has no one site zone yet."""
    return now - now % 86400


def windows(rows, now: float) -> dict:
    """Last hour and today, from rows read since min(day_start, now - ABANDONED_S)."""
    return {"hour": _window([e for e in rows if e.queued_at >= now - ABANDONED_S], now, False),
            "today": _window([e for e in rows if e.queued_at >= day_start(now)], now, True)}


def _abandoned(rows, now: float):
    """A caller who left while queued or offered: the row closed with the call's end and no person ever accepted. Last hour."""
    return [e for e in rows if e.state == "closed" and e.outcome == "call_ended" and e.accepted_at is None
            and e.ended_at is not None and e.ended_at >= now - ABANDONED_S]


def _unstaffed(rows, now: float) -> dict:
    """Today's calls that went unstaffed, by why: nobody signed in, or the queue was closed for the hours."""
    today = [e for e in rows if e.state == "unstaffed" and e.queued_at >= day_start(now)]
    return {"nobody_signed_in": sum(e.snapshot.hours_open for e in today), "outside_hours": sum(not e.snapshot.hours_open for e in today)}


def _nobody_ready(members) -> str | None:
    """Why no one can take a waiting call, or None when someone is ready.
    shortcut: skills are ignored (a ready person without the skill still counts as ready); add a skill match when routing needs it."""
    states = {m["presence"] for m in members}
    if "ready" in states:
        return None
    return "everyone_busy" if "on_call" in states else "everyone_not_ready" if states - {"offline"} else "nobody_signed_in"


def view(ctx: Ctx, eng: EscalationEngine) -> dict:
    with eng.lock:
        now, open_, people, queues = eng.clock(), eng.store.all_open(), eng.store.all_presence(), eng.store.queues()
        recent = eng.store.queued_since(min(day_start(now), now - ABANDONED_S))
        metrics = windows(recent, now)
    names = {q.qid: q.name for q in queues}
    targets = {q.qid: q.sl_target_s for q in queues}
    busy = {(e.owner if e.state in ("connecting", "live") else e.offered_to): e.call_id
            for e in open_ if e.state in ("connecting", "live", "offered") and (e.owner or e.offered_to)}
    waiting = [e for e in open_ if e.state in WAITING]
    members = []
    for p in people:
        state, call_id = _presence(p, now, busy)
        members.append({"id": p.user, "name": p.display_name or p.user, "presence": state, "since": iso_z(p.since), "call_id": call_id})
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
                           "detail_code": "waited_for_person", "raised_at": iso_z(e.queued_at + e.snapshot.sl_target_s),
                           "waited_seconds": int(now - e.queued_at)})
        if e.reason in LOCK_REASONS:
            alerts.append({"id": _id(e.eid, "lock"), "kind": "guard_lock", "call_id": e.call_id, "caller_label": label,
                           "line": line or _line(ctx, e.call_id), "detail_code": LOCK_REASONS[e.reason],
                           "raised_at": iso_z(e.queued_at), "waited_seconds": None})
    snapshots, signals = ctx.fresh_all(), ctx.store.latest_signals()
    live = {c["id"] for c in snapshots if c["state"] != "ended"}
    for call_id, name, value, at in signals:  # the observer's newest signal per call and name
        if call_id in live and (name, value) in OBSERVER_ALERTS:
            kind = "observer_weak_quality" if name == "quality" else "observer_frustrated"
            alerts.append({"id": _id(call_id, kind), "kind": kind, "call_id": call_id, "caller_label": _label(call_id),
                           "line": _line(ctx, call_id), "detail_code": value, "raised_at": at, "waited_seconds": None})
    for call_id, name, _value, at in ctx.store.latest_interventions():  # an observer flag: one alert per call until it ends
        if call_id in live and name == "flag":
            alerts.append({"id": _id(call_id, "observer_flag"), "kind": "observer_flag", "call_id": call_id, "caller_label": _label(call_id),
                           "line": _line(ctx, call_id), "detail_code": "flag", "raised_at": at, "waited_seconds": None})
    for q in queues:  # waiting and nobody ready: the caller queues until max_wait with no one told
        w = sorted((e for e in waiting if e.qid == q.qid and e.state == "queued"), key=lambda e: e.queued_at)
        if w and (why := _nobody_ready(members)):
            alerts.append({"id": _id(q.qid, "nobody_ready"), "kind": "nobody_ready", "call_id": w[0].call_id, "caller_label": _label(w[0].call_id),
                           "line": _line(ctx, w[0].call_id), "queue": q.name, "detail_code": why, "raised_at": iso_z(w[0].queued_at),
                           "waited_seconds": int(now - w[0].queued_at)})
    gone = [{"id": _id(e.eid, "abandoned"), "call_id": e.call_id, "caller_label": _label(e.call_id), "queue_name": names.get(e.qid, e.qid),
             "waited_seconds": int(e.ended_at - e.queued_at), "at": iso_z(e.ended_at)} for e in _abandoned(recent, now)]
    for g in gone:
        alerts.append({"id": g["id"], "kind": "call_abandoned", "call_id": g["call_id"], "caller_label": g["caller_label"],
                       "line": _line(ctx, g["call_id"]), "queue": g["queue_name"], "detail_code": "left_in_queue",
                       "raised_at": g["at"], "waited_seconds": g["waited_seconds"]})
    for c in snapshots:  # a tool result crossed its limit: the flow's edge (or a person) deals with it, staff should know
        if c["id"] in live and c.get("over_limit"):
            active = getattr(c.get("record"), "active", None)
            alerts.append({"id": _id(c["id"], "over_limit"), "kind": "tool_over_limit", "call_id": c["id"], "caller_label": _label(c["id"]),
                           "line": _line(ctx, c["id"]), "detail_code": "result_over_limit", "raised_at": iso_z(c.get("over_limit_at") or now),
                           "waited_seconds": None, "count": c["over_limit"],
                           **({"agent": active} if isinstance(active, str) and AGENT.fullmatch(active) else {})})
    alerts.sort(key=lambda a: a["raised_at"], reverse=True)
    # a service alert has no call; it comes first and is never cut by the cap on call alerts
    service = ctx.service.alerts(snapshots, [q["waiting"] for q in counts], signals, now) if ctx.service else []
    return {"server_time": iso_z(now), "members": members, "queues": counts, "metrics": metrics,
            "waiting": [{"id": _id(e.eid, "wait"), "call_id": e.call_id, "caller_label": _label(e.call_id), "reason": e.reason,
                         "queue_name": names.get(e.qid, e.qid), "offered_to": e.offered_to, "since": iso_z(e.queued_at),
                         "target_seconds": targets.get(e.qid)} for e in waiting],
            "abandoned": sorted(gone, key=lambda g: g["at"], reverse=True), "unstaffed": _unstaffed(recent, now),
            "alerts": service + alerts[:MAX_ALERTS], "truncated": len(alerts) > MAX_ALERTS}
