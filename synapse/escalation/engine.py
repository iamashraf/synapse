"""Escalation engine: applies the machine's moves to the store, one transaction per call.

Events and audit rows go out after the commit; media hooks run after the lock is released. The one exception is
accept(): its token is minted before the transaction, so a failed mint changes nothing."""
import json
import re
import logging
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from synapse.audit.row import AuditEvent, SubjectRef
from synapse.guard import mask_display
from synapse.knowledge.escalation import is_iso_date
from synapse.tracing import emit_span

from . import machine, presence as pres
from .hours import is_open, parse_hours
from .model import (FINAL_STATES, Escalation, EscalationEvent, Hooks, MediaUnavailable, NoHooks, Presence,
                    PresenceEvent, Queue, QueueEvent, Snapshot, mode_of)
from .router import pick_offers, pick_routed
from .settings import Change, RoutingDoc, diff, validate_routing
from .store import EscalationStore

log = logging.getLogger("synapse.escalation")

# One fixed, registered audit reason per state: never built from data.
MOVE_REASON = {"queued": "escalation queued", "offered": "escalation offered", "connecting": "escalation connecting",
               "live": "escalation live", "returned": "escalation returned", "unstaffed": "escalation unstaffed",
               "closed": "escalation closed"}

_HIGH = ("ai_flag", "supervisor_flag", "consult_take_call")
_MAX_ATTACHMENT = 12288
_REASSURE_S = 45
_MEDIA_LOST_S = 20
_MAX_TRANSFERS = 3  # per call: a queue-to-queue ping-pong ends here and the person keeps the customer
_LEFT_PAGES = 8  # the page ids remembered per user; more than that many closes in one mark is not a real desk
# a late wrap-up save is refused this long after the wrap-up could have run out (end + two wrap-up times): a form open
# longer is abandoned, and the mark keeps no time of its own
_LATE_SAVE_S = 30 * 60


def _is_shape(k, v) -> bool:
    """A real ISO date under effective_date is kept (the mask would withhold it); anything else under that key is masked."""
    return k == "effective_date" and is_iso_date(v)


def _masked(v):
    """Every string leaf (and dict key) through mask_display: a card, a PIN or spoken digits in any field of the attachment."""
    if isinstance(v, str):
        return mask_display(v)
    if isinstance(v, dict):
        return {mask_display(str(k)): x if _is_shape(k, x) else _masked(x) for k, x in v.items()}
    return [_masked(x) for x in v] if isinstance(v, list) else v


class EscalationRefused(Exception):
    """A move the table or the presence rules do not allow. `code` is fixed text."""
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Moved:
    eid: str | None  # None: a capped trigger opened no row
    state: str
    row: str
    priority: str
    directives: tuple[str, ...]
    mode: str


Opened = Moved


@dataclass(frozen=True)
class Facts:
    eid: str | None
    state: str | None
    priority: str | None
    offered_to: str | None
    owner: str | None
    qid: str | None


@dataclass(frozen=True)
class QueueView:
    counts: tuple[QueueEvent, ...]
    escalations: tuple[Escalation, ...]


class _Op:
    """What one transaction collects and the engine flushes after the commit."""
    def __init__(self):
        self.post: list[Callable[[], None]] = []
        self.audits: list[Escalation] = []
        self.qids: set[str] = set()
        self.routes: list[tuple[Escalation, str, int]] = []  # (row, registered routing reason, routing_mode)
        self.moves: list[tuple[Escalation, str]] = []  # (row, event name): one span each, after the commit


# Effect handlers: (engine, op, row, effect, now, said) -> row. Keyed by the machine's effect class name.
def _say(eng, op, e, fx, now, said):
    eng.store.add_directive(e.call_id, e.eid, fx.key, now)
    said.append(fx.key)
    return replace(e, last_directive_at=now)


def _set_presence(eng, op, e, fx, now, said):
    p = eng.store.presence(fx.user)
    if p is None:
        return e
    wrap = fx.state == "wrap_up"
    eng._put_presence(op, replace(
        p, state=fx.state, reason=fx.reason, since=now,
        last_idle_at=now if fx.state == "ready" else p.last_idle_at,
        wrapup_until=now + e.snapshot.wrapup_s if wrap else None, wrapup_extended=False,
        wrapup_expired=None if fx.state in ("wrap_up", "on_call") else p.wrapup_expired))  # another call: a late save is for it, never the old one
    return e  # fx.forced_note: no column holds it yet (see report)


def _deadline(eng, op, e, fx, now, said):
    field = {"max_wait": "max_wait_at", "ring": "offer_expires", "connect": "connect_deadline"}[fx.name]
    return replace(e, **{field: fx.at})


def _post(call):
    def handler(eng, op, e, fx, now, said):
        op.post.append(lambda: call(eng.hooks, e, fx))
        return e
    return handler


EFFECT_HANDLERS = {
    "Say": _say,
    "SetMode": lambda eng, op, e, fx, now, said: e,  # mode is derived from the state (Ruling 9)
    "SetPresence": _set_presence,
    "MintToken": lambda eng, op, e, fx, now, said: e,  # minted by accept() before the transaction
    "RevokeToken": _post(lambda h, e, fx: h.revoke_token(e.call_id, fx.user)),
    "OnLive": _post(lambda h, e, fx: h.on_live(e.call_id, fx.user)),
    "Outcome": lambda eng, op, e, fx, now, said: replace(e, outcome=fx.text),
    "RaisePriority": lambda eng, op, e, fx, now, said: replace(e, priority="high"),
    "Deadline": _deadline,
    "AddDeclined": lambda eng, op, e, fx, now, said: replace(e, declined_by=(*e.declined_by, fx.user)),
    "SetOwner": lambda eng, op, e, fx, now, said: replace(e, owner=fx.user),
}


def _event_fields(ev, e: Escalation, now: float) -> Escalation:
    if isinstance(ev, machine.Accept):
        return replace(e, owner=ev.user, accepted_at=now)
    if isinstance(ev, machine.Offer):
        return replace(e, offered_to=ev.user)
    if isinstance(ev, machine.TrackSeen):
        return replace(e, live_at=now)
    if isinstance(ev, machine.ConnectTimeout):
        return replace(e, owner=None, accepted_at=None)
    return e


def _check_owner(e: Escalation | None, owner: str | None) -> None:
    """In the move's own transaction: a caller that checked the owner earlier is refused if a take-over came in between."""
    if owner is not None and e is not None and e.owner != owner:
        raise EscalationRefused("conflict")


def _new_eid() -> str:
    """12 random hex. An id with a run of 8 digits would look like a card number to the audit scan and its row would be
    refused (about 1 in 12 ids), so such an id is drawn again."""
    while True:
        eid = secrets.token_hex(6)
        if not re.search(r"[0-9]{8}", eid):
            return eid


class EscalationEngine:
    def __init__(self, store: EscalationStore, *, events, hooks: Hooks | None = None,
                 audit: Callable[[AuditEvent], None] | None = None, clock=time.time, lock=None,
                 fence: Callable[[], None] | None = None):
        """fence(): run under the lock before every move; it raises to refuse the move (a caller fenced out since its check)."""
        self.store, self.events, self.hooks = store, events, hooks or NoHooks()
        self.audit, self.clock, self.lock, self.fence = audit, clock, lock or threading.RLock(), fence

    # transaction plumbing
    def _do(self, fn):
        op = _Op()
        with self.lock:
            if self.fence is not None:
                self.fence()
            try:
                with self.store.tx():
                    res = fn(op)
                    for qid in sorted(op.qids):
                        self._queue_event(qid)
            except BaseException:
                self.events.discard()
                raise
            self.events.publish()
        for e in op.audits:
            self._emit_audit(e)
        for e, event in op.moves:
            emit_span("escalation.move", {"synapse.esc.id": e.eid, "synapse.esc.event": event, "synapse.esc.state": e.state,
                                          "synapse.esc.mode": mode_of(e.state), "synapse.esc.reason": MOVE_REASON[e.state]}, e.call_id)
        for e, why, mode in op.routes:
            self._emit(e.call_id, why)
            emit_span("escalation.route", {"synapse.esc.id": e.eid, "synapse.esc.routing_mode": mode,
                                           "synapse.esc.route_reason": why}, e.call_id)
        for call in op.post:
            try:
                call()
            except Exception as exc:  # the move is committed; the class name only, the text may hold secrets
                log.error("escalation hook failed: %s", type(exc).__name__)
        return res

    def _emit_audit(self, e: Escalation) -> None:
        self._emit(e.call_id, MOVE_REASON[e.state])

    def _emit(self, call_id: str, reason: str) -> None:
        if self.audit is None:
            return
        try:  # shortcut: no `resource` yet, though the row pattern takes esc:<eid> (eids are 12 hex); add it when audit= is wired
            self.audit(AuditEvent(kind="outcome", action="escalation.move", decision="ok", rule_id="P-ESC-SYS",
                                  reason=reason, subject=SubjectRef(identity="callstate"),
                                  call_id=call_id))
        except Exception as exc:
            log.error("escalation audit failed: %s", type(exc).__name__)

    def _queue_event(self, qid: str) -> None:
        q = [e for e in self.store.all_open() if e.qid == qid and e.state == "queued"]
        now = self.clock()
        self.events.append(None, "queue", QueueEvent(
            qid=qid, queued=len(q), oldest_wait_s=max((now - e.queued_at for e in q), default=0.0)).model_dump())

    def _put_presence(self, op, p: Presence) -> None:
        old = self.store.presence(p.user)
        self.store.put_presence(p)
        if old is None or (old.state, old.reason) != (p.state, p.reason):
            self.events.append(None, "presence", PresenceEvent(
                user=p.user, state=p.state, reason=p.reason, team=p.team).model_dump())

    def _esc_event(self, e: Escalation) -> None:
        self.events.append(e.call_id, "escalation", EscalationEvent(
            eid=e.eid, call_id=e.call_id, qid=e.qid, state=e.state, priority=e.priority, trigger=e.trigger,
            offered_to=e.offered_to, owner=e.owner, queued_at=e.queued_at).model_dump())

    # applying a move
    def _commit(self, op, e: Escalation, ev, m: machine.Move, now: float) -> Moved:
        e = _event_fields(ev, e, now)
        said: list[str] = []
        for fx in m.effects:
            e = EFFECT_HANDLERS[type(fx).__name__](self, op, e, fx, now, said)
        e = replace(e, state=m.new_state)
        if m.new_state != "offered":
            e = replace(e, offered_to=None, offer_expires=None)
        if m.new_state != "connecting":
            e = replace(e, connect_deadline=None)
        if m.new_state != "live":
            e = replace(e, media_lost_since=None)
        if m.new_state in FINAL_STATES and e.ended_at is None:
            e = replace(e, ended_at=now)
        self.store.put(e)
        self._esc_event(e)
        op.audits.append(e)
        op.moves.append((e, type(ev).__name__))
        op.qids.add(e.qid)
        if m.new_state == "returned":
            op.post.append(lambda: self.hooks.on_returned(e.call_id, e.outcome))
        return Moved(e.eid, e.state, m.row, e.priority, tuple(said), mode_of(e.state))

    def _move(self, op, e: Escalation, ev) -> Moved:
        now = self.clock()
        m = machine.step(e.state, ev, e, machine.StepCtx(now, True, True, e.snapshot))
        if isinstance(m, machine.Refusal):
            raise EscalationRefused(m.code)
        return self._commit(op, e, ev, m, now)

    def _open(self, call_id: str, owner: str | None = None) -> Escalation:
        e = self.store.open_escalation_of(call_id)
        if e is None:
            raise EscalationRefused("no_open_escalation")
        _check_owner(e, owner)
        return e

    def _on_call(self, call_id: str, ev, owner: str | None = None) -> Moved:
        return self._do(lambda op: self._move(op, self._open(call_id, owner), ev))

    def _offered(self, user: str, eid: str) -> Escalation:
        e = self.store.get(eid)
        if e is None or e.state != "offered" or e.offered_to != user:
            raise EscalationRefused("not_offered_to_user")
        return e

    # escalation calls
    def trigger(self, call_id, agent_name, trigger, reason, *, attachment=None, kind: str = "voice",
                admit: Callable[[], bool] | None = None) -> Opened:
        """`admit`, when given, is asked (and counts) for every trigger that would open a new row, whatever its name or
        priority: nothing is exempt. False opens none and says the fixed `escalation_limit` line instead."""
        if attachment is not None and len(json.dumps(attachment)) > _MAX_ATTACHMENT:
            raise EscalationRefused("attachment_too_large")
        if attachment is not None:  # shown to a person: every string masked before it is stored (ids included: withheld, never leaked)
            attachment = _masked(attachment)
            if len(json.dumps(attachment)) > _MAX_ATTACHMENT:  # masking can lengthen text ("[number withheld]")
                raise EscalationRefused("attachment_too_large")
        return self._do(lambda op: self._trigger(op, call_id, agent_name, trigger, reason, attachment, kind, admit))

    def _trigger(self, op, call_id, agent_name, trigger, reason, attachment, kind="voice", admit=None) -> Moved:
        now = self.clock()
        ev = machine.Trigger(trigger, reason, "high" if trigger in _HIGH else "normal")
        cur = self.store.open_escalation_of(call_id)
        if cur:
            return self._move(op, cur, ev)
        if admit is not None and not admit():
            self.store.add_directive(call_id, None, "escalation_limit", now)  # no row: the call stays with the AI
            return Moved(None, "refused", "cap", ev.priority, ("escalation_limit",), "active")
        q = self.store.queue_for(agent_name)
        fb = self.store.setting("skill_fallback_s")
        open_now = is_open(parse_hours(q.hours), q.tz, now)
        snap = Snapshot(q.ring_s, q.max_wait_s, q.sl_target_s, q.wrapup_s, q.skills, 60 if fb is None else fb, open_now)
        signed_in = any(pres.signed_in(p, now) for p in self.store.all_presence())
        m = machine.step(None, ev, None, machine.StepCtx(now, signed_in, open_now, snap))
        e = Escalation(eid=_new_eid(), call_id=call_id, kind=kind, qid=q.qid, state="queued",
                       priority=ev.priority, trigger=trigger, reason=reason, queued_at=now, offered_to=None,
                       offer_expires=None, owner=None, accepted_at=None, connect_deadline=None, live_at=None,
                       ended_at=None, outcome=None, declined_by=(), attachment=attachment, snapshot=snap,
                       max_wait_at=None, last_directive_at=None, media_lost_since=None)
        return self._commit(op, e, ev, m, now)

    def cancel(self, call_id): return self._on_call(call_id, machine.Cancel())
    def track_seen(self, call_id, owner=None): return self._on_call(call_id, machine.TrackSeen(), owner)
    def hand_back(self, call_id): return self._on_call(call_id, machine.HandBack())
    def hand_back_by(self, user, eid) -> Moved:  # the owner's own live escalation only; anything else is a conflict
        def f(op):
            e = self.store.get(eid)
            if e is None or e.owner != user or e.state != "live":
                raise EscalationRefused("conflict")
            return self._move(op, e, machine.HandBack())
        return self._do(f)

    def take_over(self, call_id, user, *, display_name=None, team=None, ai=None) -> Moved:
        """`user` (a supervisor, often with no desk presence) becomes the person on a live call (R14). A busy taker is
        refused before the call is looked at. The token is minted before the transaction, as accept's is. The taker's row
        gets their name, team and a fresh beat; one with no row gets one. A voice taker has the media grace to join the room;
        a chat taker's beats keep the call. The row is marked, so the taker's wrap-up ends offline, never in offers.
        `ai` = (agent name, kind, attachment): the caller checked the call is live and has no person, so a call with no open
        row gets a new one, live at once with the taker as owner (R21); the same media grace bounds a taker who never joins."""
        def busy():
            p = self.store.presence(user)
            if self.store.open_owned_by(user) is not None or (p is not None and p.state in ("reserved", "on_call", "wrap_up")):
                raise EscalationRefused("taker_busy")

        def current():
            e = self.store.open_escalation_of(call_id)
            if e is None and ai is None:
                raise EscalationRefused("no_open_escalation")
            if e is not None and e.state != "live":
                raise EscalationRefused("not_live")
            return e

        with self.lock:
            busy()
            current()
        self.hooks.mint_token(call_id, user)  # MediaUnavailable: nothing written

        def f(op):
            busy()
            e = current()
            now, p = self.clock(), self.store.presence(user)
            base = p or Presence(user, "offline", None, now, now, None, (), None, user, None, False)
            self.store.put_presence(replace(base, display_name=display_name or base.display_name, team=team or base.team,
                                            last_heartbeat=now, left_at=None, left_pages=()))  # a refused move rolls this back
            if e is None:
                return self._take_from_ai(op, call_id, user, ai, now)
            att = e.attachment or {}
            # who lost the row and when: My calls labels each person, not the row; a second take-over adds to the list
            e = replace(e, attachment={**att, "taken_over": True, "taken_from": [*att.get("taken_from", []), e.owner], "taken_over_at": now},
                        media_lost_since=None if e.kind == "chat" else now)
            return self._move(op, e, machine.TakeOver(user))
        try:
            return self._do(f)
        except Exception:
            try:
                self.hooks.revoke_token(call_id, user)
            except Exception as exc:
                log.error("escalation hook failed: %s", type(exc).__name__)
            raise

    def _take_from_ai(self, op, call_id, user, ai, now) -> Moved:
        agent_name, kind, attachment = ai
        q = self.store.queue_for(agent_name)
        fb = self.store.setting("skill_fallback_s")
        snap = Snapshot(q.ring_s, q.max_wait_s, q.sl_target_s, q.wrapup_s, q.skills, 60 if fb is None else fb, True)
        e = Escalation(eid=_new_eid(), call_id=call_id, kind=kind, qid=q.qid, state="live", priority="high",
                       trigger="supervisor_flag", reason="supervisor", queued_at=now, offered_to=None, offer_expires=None,
                       owner=user, accepted_at=now, connect_deadline=None, live_at=now, ended_at=None, outcome=None,
                       declined_by=(), attachment={**_masked(attachment or {}), "taken_over": True, "taken_from": [], "taken_over_at": now},
                       snapshot=snap, max_wait_at=None, last_directive_at=None,
                       media_lost_since=None if kind == "chat" else now)  # a voice taker who never joins: R13 hands back
        m = machine.step(None, machine.TakeOver(user), None, machine.StepCtx(now, True, True, snap))
        return self._commit(op, e, machine.TakeOver(user), m, now)

    def transfer(self, user, eid, qid) -> Moved:
        """The owner moves their live escalation to queue `qid`: the row closes (R19) and a new one for the same call queues
        there (R20), never offered back to `user`. Every refusal is checked before the first write."""
        def f(op):
            now = self.clock()
            e = self.store.get(eid)
            if e is not None and e.owner == user and e.state == "closed" and e.outcome == "transferred":
                n = self.store.transfer_of(e.eid)  # a retry after a lost answer, matched by its link: nothing written
                if n is not None and n.qid == qid:
                    if n.state in ("queued", "offered", "connecting", "live"):
                        return Moved(n.eid, n.state, "R20", n.priority, (), mode_of(n.state))
                    return Moved(e.eid, "transferred", "R20", e.priority, (), mode_of(e.state))  # the new row has ended since
            if e is None or e.owner != user or e.state != "live":
                raise EscalationRefused("conflict")
            queues = {q.qid: q for q in self.store.queues()}
            q = queues.get(qid)
            if q is None or qid == e.qid:
                raise EscalationRefused("bad_target")
            open_now = is_open(parse_hours(q.hours), q.tz, now)
            if not open_now or not self._staffed(user, now, q):
                raise EscalationRefused("target_unavailable")
            if self.store.transfers_of(e.call_id) >= _MAX_TRANSFERS:
                raise EscalationRefused("transfer_limit")
            self._move(op, e, machine.Transfer(user, qid))
            fb = self.store.setting("skill_fallback_s")
            snap = Snapshot(q.ring_s, q.max_wait_s, q.sl_target_s, q.wrapup_s, q.skills, 60 if fb is None else fb, open_now)
            old = queues.get(e.qid)
            # queued_at is now, not the first queueing: an old time would pass the skill fallback at once and offer the
            # call to anyone in the target queue. Priority, not wait time, is the lever if a transfer must jump the queue.
            new = Escalation(eid=_new_eid(), call_id=e.call_id, kind=e.kind, qid=qid, state="queued", priority=e.priority,
                             trigger="transfer", reason=e.reason, queued_at=now, offered_to=None, offer_expires=None,
                             owner=None, accepted_at=None, connect_deadline=None, live_at=None, ended_at=None, outcome=None,
                             declined_by=(user,), attachment={**{k: v for k, v in (e.attachment or {}).items() if k not in ("taken_over", "taken_from", "taken_over_at")},
                                         "transferred_from": old.name if old else e.qid,
                                         "transfer_of": e.eid},  # the link a retry is matched on
                             snapshot=snap, max_wait_at=None, last_directive_at=None, media_lost_since=None)
            m = self._commit(op, new, machine.Transfer(user, qid), machine.open_transfer(machine.StepCtx(now, True, open_now, snap)), now)
            op.post.append(lambda: self._emit(e.call_id, "escalation transferred"))
            return m
        return self._do(f)

    def _staffed(self, user, now, q) -> bool:
        """Someone other than `user` the router could offer `q`'s call to at once: ready, reachable, with the queue's skills.
        What a transfer target needs, and what the target list shows."""
        need = set(q.skills)
        return any(p.user != user and p.state == "ready" and pres.reachable(p, now) and need <= set(p.skills)
                   for p in self.store.all_presence())

    def transfer_targets(self, user, eid) -> list[tuple[Queue, bool, bool]]:
        """(queue, open now, staffed) for every queue but the escalation's own, by name; the owner of a live row only."""
        with self.lock:
            now, e = self.clock(), self.store.get(eid)
            if e is None or e.owner != user or e.state != "live":
                raise EscalationRefused("conflict")
            return [(q, is_open(parse_hours(q.hours), q.tz, now), self._staffed(user, now, q))
                    for q in sorted(self.store.queues(), key=lambda q: q.name) if q.qid != e.qid]

    def call_ended(self, call_id) -> Moved | None:
        def f(op):
            e = self.store.open_escalation_of(call_id)
            return self._move(op, e, machine.CallEnded()) if e else None
        return self._do(f)

    def decline(self, user, eid) -> Moved:
        return self._do(lambda op: self._move(op, self._offered(user, eid), machine.Decline(user)))

    def accept(self, user, eid) -> Moved:
        with self.lock:
            e = self._offered(user, eid)
        try:
            self.hooks.mint_token(e.call_id, user)  # before the transaction: a failure changes nothing
        except MediaUnavailable:
            self._do(lambda op: self._esc_event(e))  # the refusal event: the row as it stands
            raise
        try:
            return self._do(lambda op: self._move(op, self._offered(user, eid), machine.Accept(user)))
        except Exception:
            try:
                self.hooks.revoke_token(e.call_id, user)
            except Exception as exc:
                log.error("escalation hook failed: %s", type(exc).__name__)
            raise

    def media_lost(self, call_id, since: float, owner: str | None = None) -> None:
        def f(op):
            e = self.store.open_escalation_of(call_id)
            _check_owner(e, owner)
            if e and e.state == "live" and e.media_lost_since is None:
                self.store.put(replace(e, media_lost_since=since))
        self._do(f)

    def media_ok(self, call_id, owner: str | None = None) -> None:
        def f(op):
            e = self.store.open_escalation_of(call_id)
            _check_owner(e, owner)
            if e and e.media_lost_since is not None:
                self.store.put(replace(e, media_lost_since=None))
        self._do(f)

    # presence calls
    def set_presence(self, user, state, reason=None, *, skills=None, team=None, display_name=None) -> None:
        def f(op):
            now, cur = self.clock(), self.store.presence(user)
            err = pres.valid_move(cur.state if cur else "offline", cur.reason if cur else None, state, reason)
            if err:
                raise EscalationRefused(err)
            base = cur or Presence(user, "offline", None, now, now, None, (), None, user, None, False)
            if base.state == "wrap_up":  # the header toggle with the form open: a late save still counts
                base = replace(base, wrapup_expired=(e := self._wrapped(base)) and e.eid)
            self._put_presence(op, replace(
                base, state=state, reason=reason, since=base.since if (base.state, base.reason) == (state, reason) else now,
                last_heartbeat=now, last_idle_at=now if state == "ready" and base.state != "ready" else base.last_idle_at,
                skills=base.skills if skills is None else tuple(skills), team=team or base.team,
                display_name=display_name or base.display_name, wrapup_until=None, wrapup_extended=False,
                left_at=None, left_pages=()))  # a hand move comes from an open page
        self._do(f)

    def heartbeat(self, user, page: str | None = None) -> tuple[str, str | None] | None:
        """Refresh the beat and answer the state and reason the desk should show; None when the user has no presence row.
        A late beat from the page that said it was leaving is not a sign of life; a beat from any other page clears the mark."""
        def f(op):
            p = self.store.presence(user)
            if p:
                if page is None or page not in p.left_pages:
                    p = replace(p, last_heartbeat=self.clock(), left_at=None, left_pages=())
                    self.store.put_presence(p)
                return p.state, p.reason
            return None
        return self._do(f)

    def leaving(self, user, page: str | None = None) -> None:
        """The desk page `page` is closing (or reloading): its held offers go back to the queue without barring the user,
        and the grace starts on their live chat. The user is marked: no offers until another page beats, and a ready user
        is set not_ready after the grace without one (the tick). State is never changed here: a reload restores the desk from it."""
        def f(op):
            now = self.clock()
            for e in self.store.all_open():
                if e.state == "offered" and e.offered_to == user:
                    self._move(op, e, machine.Decline(user, left=True))
                elif e.state == "live" and e.kind == "chat" and e.owner == user and e.media_lost_since is None:
                    self.store.put(replace(e, media_lost_since=now))
            p = self.store.presence(user)  # read after the declines: a declined offer has moved it
            if p:
                pages = p.left_pages if page is None or page in p.left_pages else (*p.left_pages, page)[-_LEFT_PAGES:]
                self.store.put_presence(replace(p, left_at=now, left_pages=pages))
        self._do(f)

    def _wrapping(self, user) -> Presence:
        p = self.store.presence(user)
        if p is None or p.state != "wrap_up":
            raise EscalationRefused("not_in_wrap_up")
        return p

    def _wrapped(self, p: Presence) -> Escalation | None:
        """Only the row whose end began this wrap-up: after a takeover the user owns no final row of this call, and their
        previous call's disposition must stay as saved."""
        e = self.store.last_final_owned_by(p.user)
        return e if e is not None and e.ended_at is not None and e.ended_at >= p.since else None

    def wrapup_saved(self, user, disposition: str | None = None) -> tuple[str, str | None]:
        """Saves the disposition and answers the user's presence state and the eid it wrote (None: nothing written). In wrap-up
        the user goes back to ready (a taker: offline). After the wrap-up ran out (the tick), a late save still records it on
        that call's row, once, if the user has taken no call since and the bound has not passed; presence is left as it is."""
        def check(e):
            if disposition is not None and (e is not None and e.outcome == "transferred") != (disposition == "transferred"):
                raise EscalationRefused("invalid_disposition")  # only a real transfer says transferred

        def f(op):
            p = self.store.presence(user)
            if p is not None and p.state != "wrap_up" and p.wrapup_expired and disposition is not None:
                e = self.store.get(p.wrapup_expired)  # the mark is cleared when another call starts or ends, so it is that call's row
                if e is not None and self.store.open_owned_by(user) is None and \
                        self.clock() <= (e.ended_at or 0) + 2 * e.snapshot.wrapup_s + _LATE_SAVE_S:  # connecting sets no presence: checked here
                    check(e)
                    self.store.put(replace(e, outcome=disposition))
                    self.store.put_presence(replace(p, wrapup_expired=None))  # once
                    return p.state, e.eid
            p = self._wrapping(user)
            e = self._wrapped(p)
            check(e)
            wrote = disposition is not None and e is not None
            if wrote:
                self.store.put(replace(e, outcome=disposition))
            return self._after_wrap(op, p, e), e.eid if wrote else None
        return self._do(f)

    def extend_wrapup(self, user) -> None:
        def f(op):
            p = self._wrapping(user)
            if p.wrapup_extended:
                raise EscalationRefused("wrap_up_already_extended")
            self.store.put_presence(replace(p, wrapup_until=p.wrapup_until + (p.wrapup_until - p.since),
                                            wrapup_extended=True))
        self._do(f)

    def _after_wrap(self, op, p: Presence, e: Escalation | None) -> str:
        """Where a wrap-up ends: ready, or offline for a take-over's taker, who never asked for offers."""
        if e is not None and (e.attachment or {}).get("taken_over"):
            self._put_presence(op, replace(p, state="offline", reason=None, since=self.clock(), wrapup_until=None, wrapup_extended=False))
            return "offline"
        self._ready(op, p)
        return "ready"

    def _ready(self, op, p: Presence) -> None:
        now = self.clock()
        self._put_presence(op, replace(p, state="ready", reason=None, since=now, last_idle_at=now,
                                       wrapup_until=None, wrapup_extended=False))

    # the clock
    def tick(self) -> list[Moved]:
        return self._do(self._tick)

    def _tick(self, op) -> list[Moved]:
        now, out = self.clock(), []
        def silent():
            for p in self.store.all_presence():
                n = pres.expire_heartbeat(p, now)
                if n:
                    self._put_presence(op, n)

        silent()
        # a mark lasts the heartbeat ttl, longer than the chat grace, so a slow or throttled tab is not set away. No page beat
        # since the mark, so the silent() sweep above has already set a ready user not_ready by then; the mark only ends here.
        for p in self.store.all_presence():
            if p.left_at is not None and now - p.left_at >= pres.HEARTBEAT_TTL:
                self.store.put_presence(replace(p, left_at=None, left_pages=()))

        def due(state, make, test):
            for e in self.store.all_open():
                if e.state == state and test(e):
                    out.append(self._move(op, e, make(e)))

        due("offered", lambda e: machine.RingExpired(e.offered_to), lambda e: (e.offer_expires or now + 1) <= now)
        due("connecting", lambda e: machine.ConnectTimeout(), lambda e: (e.connect_deadline or now + 1) <= now)
        due("queued", lambda e: machine.MaxWait(), lambda e: (e.max_wait_at or now + 1) <= now)
        # a chat has no room to report its person gone: a silent owner (no beat for the TTL) starts the same grace;
        # a beat after the grace started (a reload) ends it. Voice rows keep the room's own media_lost/media_ok.
        for e in self.store.all_open():
            if e.state != "live" or e.kind != "chat" or not e.owner:
                continue
            p = self.store.presence(e.owner)
            gone = p is None or now - p.last_heartbeat >= pres.HEARTBEAT_TTL
            if gone and e.media_lost_since is None:
                self.store.put(replace(e, media_lost_since=now))
            elif not gone and e.media_lost_since is not None and p.last_heartbeat > e.media_lost_since:
                self.store.put(replace(e, media_lost_since=None))
        due("live", lambda e: machine.MediaLost(),
            lambda e: e.media_lost_since is not None and now - e.media_lost_since >= _MEDIA_LOST_S)
        due("queued", lambda e: machine.ReassureDue(),
            lambda e: now - (e.queued_at if e.last_directive_at is None else e.last_directive_at) >= _REASSURE_S)
        silent()  # a missed offer above leaves a silent agent not_ready: settle it now so a second tick has nothing to do
        for p in self.store.all_presence():
            if p.state == "wrap_up" and p.wrapup_until is not None and p.wrapup_until <= now:
                self._after_wrap(op, replace(p, wrapup_expired=(e := self._wrapped(p)) and e.eid), e)  # the form may still be open
        queued = [e for e in self.store.all_open() if e.state == "queued"]
        fb = self.store.setting("skill_fallback_s")
        mode = m if (m := self.store.setting("routing_mode")) in (1, 2) else 0  # junk stored value = default; 0 (unset): the idle-longest pick; 1: rules; 2: rules then scored
        queues = {q.qid: q for q in self.store.queues()}
        agents = self.store.all_presence()  # the router offers to reachable users only: a marked user's page has gone, no offer until one beats
        fb = 60 if fb is None else fb
        if not mode:
            for eid, user in pick_offers(queued, agents, queues, now, fallback_s=fb):
                out.append(self._move(op, self.store.get(eid), machine.Offer(user)))
            return out
        opens = {}
        for e in self.store.all_open():
            if e.owner and e.state in ("connecting", "live"):
                opens[e.owner] = opens.get(e.owner, 0) + 1
        history = {qid: self.store.closed_in(qid) for qid in {e.qid for e in queued}} if mode == 2 else {}
        for eid, user, why in pick_routed(queued, agents, queues, opens, history, now, use_scored=mode == 2):
            e = self.store.get(eid)
            out.append(self._move(op, e, machine.Offer(user)))
            op.routes.append((e, why, mode))
        return out

    def recover(self) -> None:
        self.store.all_open()  # deadlines are stored on the rows; the first tick fires any that are overdue

    # reads
    def mode(self, call_id):
        with self.lock:
            e = self.store.open_escalation_of(call_id)
        return mode_of(e.state) if e else "active"

    def person_state(self, call_id) -> str | None:
        """What the customer's chat says about a person: "queued" while waiting for one (offered and connecting too),
        "person_joined" while live, "person_left" once a live row went back to the AI, None otherwise. Never a name."""
        with self.lock:
            e = self.store.open_escalation_of(call_id) or self.store.last_of_call(call_id)
        if e is None:
            return None
        if e.state in ("queued", "offered", "connecting"):
            return "queued"
        if e.state == "live":
            return "person_joined"
        return "person_left" if e.state == "returned" and e.live_at is not None else None

    def directives(self, call_id, after):
        with self.lock:
            return self.store.directives_after(call_id, after)

    def directive_json(self, call_id, after):
        """The worker poll's answer: each directive as JSON; a person_say names its author's display name."""
        with self.lock:
            def name(d):
                p = self.store.presence(d.author) if d.key == "person_say" and d.author else None
                return p.display_name if p else ""
            return [d.as_json(name(d)) for d in self.store.directives_after(call_id, after)]

    def directive_state(self, call_id, seq):
        with self.lock:
            return self.store.directive_state(call_id, seq)

    def take_person_directive(self, call_id, seq) -> bool:
        """Call-state's transcript route calls this in the same transaction that stores the person's line."""
        with self.lock:
            return self.store.take_person_directive(call_id, seq)

    def directive_cursor(self, call_id) -> int:
        with self.lock:
            return self.store.directive_cursor(call_id)

    def say(self, user, eid, text) -> int:
        """The owner's typed turn becomes a person_say directive. No transcript row: the worker writes those."""
        with self.lock:
            e = self.store.get(eid)
            if e is None or e.owner != user or e.state not in ("connecting", "live"):
                raise EscalationRefused("conflict")
            with self.store.tx():
                return self.store.add_directive(e.call_id, eid, "person_say", self.clock(), text, author=user)

    def purge_text(self, older_than) -> int:
        with self.lock:
            return self.store.purge_directive_text(older_than)

    def facts(self, call_id) -> Facts:
        with self.lock:
            e = self.store.open_escalation_of(call_id)
        return Facts(e.eid, e.state, e.priority, e.offered_to, e.owner, e.qid) if e else Facts(None, None, None, None, None, None)

    def queue_view(self, role, user) -> QueueView:
        with self.lock:
            now, open_ = self.clock(), self.store.all_open()
            counts = tuple(QueueEvent(
                qid=q.qid, queued=len(w := [e for e in open_ if e.qid == q.qid and e.state == "queued"]),
                oldest_wait_s=max((now - e.queued_at for e in w), default=0.0)) for q in self.store.queues())
        shown = open_ if role == "supervisor" else [e for e in open_ if e.offered_to == user]
        return QueueView(counts, tuple(shown))

    # routing
    def routing(self) -> RoutingDoc:
        with self.lock:
            fb = self.store.setting("skill_fallback_s")
            return RoutingDoc(tuple(self.store.queues()), self.store.queue_map(), 60 if fb is None else fb)

    def save_routing(self, doc, *, actor, reason) -> list[Change]:
        new = validate_routing(doc)

        def f(op):
            now, old = self.clock(), self.routing()
            before = {q.qid: q for q in old.queues}
            qs = []
            for q in new.queues:
                o = before.get(q.qid)
                keep = o is not None and replace(q, changed_by=o.changed_by, changed_at=o.changed_at) == o
                qs.append(o if keep else replace(q, changed_by=actor, changed_at=now))
            changes = diff(old, new)
            self.store.put_queues(qs, new.queue_map)
            self.store.set_setting("skill_fallback_s", new.skill_fallback_s)
            for c in changes:
                self.store.log_change(now, actor, c.field, c.old, c.new, reason)
            return changes
        return self._do(f)
