import dataclasses
import logging
import sqlite3
import threading
from typing import get_args

import pytest

from synapse.audit import reasons
from synapse.escalation import machine
from synapse.escalation.engine import _LATE_SAVE_S, MOVE_REASON, EscalationEngine, EscalationRefused
from synapse.escalation.model import EscalationEvent, MediaUnavailable, Queue, State
from synapse.escalation.presence import HEARTBEAT_TTL
from synapse.escalation.store import EscalationStore, EscalationUnavailable

CALL, CALL2, CALL3, CALL4 = "a" * 32, "b" * 32, "c" * 32, "d" * 32
T0 = 1_000_000.0


class Sink:
    def __init__(self, fail_on=None):
        self.calls, self.events, self.fail_on = [], [], fail_on

    def append(self, call_id, kind, payload):
        if kind == self.fail_on:
            raise EscalationUnavailable("boom")
        self.calls.append("append")
        self.events.append((call_id, kind, payload))
        return len(self.events)

    def publish(self):
        self.calls.append("publish")

    def discard(self):
        self.calls.append("discard")

    def kinds(self, kind):
        return [e for e in self.events if e[1] == kind]


class Hooks:
    def __init__(self, fail_mint=False, fail_revoke=False):
        self.log, self.fail_mint, self.fail_revoke = [], fail_mint, fail_revoke

    def mint_token(self, call_id, user):
        if self.fail_mint:
            raise MediaUnavailable("x")
        self.log.append(("mint", call_id, user))

    def revoke_token(self, call_id, user):
        self.log.append(("revoke", call_id, user))
        if self.fail_revoke:
            raise RuntimeError("secret detail")

    def on_live(self, call_id, user):
        self.log.append(("live", call_id, user))

    def on_returned(self, call_id, outcome):
        self.log.append(("returned", call_id, outcome))


class Env:
    def __init__(self, path, hooks=None, sink=None, hold_s=0.0, any_queue=False):
        self.t = T0
        self.hold_s, self.any_queue = hold_s, any_queue
        self.path = path
        self.sink = sink or Sink()
        self.audit = []
        self.hooks = hooks
        self.open()

    def open(self):
        self.conn = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        self.store = EscalationStore(self.conn)
        self.eng = EscalationEngine(self.store, events=self.sink, hooks=self.hooks, audit=self.audit.append,
                                    clock=lambda: self.t, hold_s=self.hold_s, any_queue=self.any_queue)

    def sign_in(self, user, state="ready", reason=None, skills=()):
        self.eng.set_presence(user, state, reason, skills=skills, team="t1", display_name=user)

    def trigger(self, call=CALL, trigger="caller_request", reason="asked_for_person", agent="front_door"):
        return self.eng.trigger(call, agent, trigger, reason)

    def row(self, call=CALL):
        return self.store.open_escalation_of(call)

    def keys(self, call=CALL, after=0):
        return [d.key for d in self.eng.directives(call, after)]


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path / "e.db", hooks=Hooks())


@pytest.fixture
def held(tmp_path):
    return Env(tmp_path / "h.db", hooks=Hooks(), hold_s=75)


def needs_cards(env):
    q = env.store.queues()[0]
    env.store.put_queues([dataclasses.replace(q, skills=("cards",))], env.store.queue_map())


def test_nobody_signed_in_holds_the_caller_and_an_agent_ready_within_the_window_gets_the_offer(held):
    r = held.trigger()
    assert (r.state, r.mode, r.directives, r.row) == ("queued", "waiting", ("holding",), "R22")
    held.t += 30
    held.eng.tick()
    assert held.row().offered_to is None
    held.sign_in("u1")
    held.eng.tick()  # the 1 s ticker: the next pass after the agent goes ready
    assert (held.row().state, held.row().offered_to) == ("offered", "u1")


def test_nobody_ever_ready_says_the_nobody_line_only_when_the_window_ends(held):
    held.trigger()
    held.t += 74.9
    held.eng.tick()
    assert held.row().state == "queued" and "nobody" not in held.keys()
    held.t += 0.1
    held.eng.tick()
    assert held.row() is None and held.eng.mode(CALL) == "active"
    assert held.keys()[0] == "holding" and held.keys()[-1] == "nobody"
    assert [e.state for e in held.store.queued_since(0)] == ["unstaffed"]


def test_the_hold_is_off_by_default_so_the_engine_alone_keeps_R1(env):
    assert env.trigger().row == "R1"


@pytest.mark.parametrize("mode", [0, 1])
def test_any_queue_offers_a_wrong_queue_ready_agent_at_once(tmp_path, mode):
    env = Env(tmp_path / "a.db", hooks=Hooks(), any_queue=True)
    env.store.set_setting("routing_mode", mode)
    needs_cards(env)
    env.sign_in("u1")
    env.trigger()
    env.eng.tick()
    assert (env.row().state, env.row().offered_to) == ("offered", "u1")


@pytest.mark.parametrize("mode", [0, 1])
def test_without_any_queue_a_wrong_queue_agent_waits_for_the_skill_fallback_as_before(env, mode):
    env.store.set_setting("routing_mode", mode)
    needs_cards(env)
    env.sign_in("u1")
    env.trigger()
    env.eng.tick()
    assert env.row().offered_to is None
    env.t += 30
    env.eng.heartbeat("u1")  # the desk beats, or the agent drops out of offers at the heartbeat TTL
    env.t += 30
    env.eng.heartbeat("u1")
    env.eng.tick()
    assert env.row().offered_to == "u1"


@pytest.mark.parametrize("mode", [0, 1])
def test_any_queue_still_prefers_the_right_queue_agent(tmp_path, mode):
    env = Env(tmp_path / "a.db", hooks=Hooks(), any_queue=True)
    env.store.set_setting("routing_mode", mode)
    needs_cards(env)
    env.sign_in("idle_longer")  # idle longest: mode 0 would pick it first on idle order alone
    env.t += 1
    env.sign_in("skilled", skills=("cards",))
    env.trigger()
    env.eng.tick()
    assert env.row().offered_to == "skilled"


def to_live(env, user="u1", call=CALL):
    env.sign_in(user)
    env.trigger(call)
    env.eng.tick()
    eid = env.store.open_escalation_of(call).eid
    env.eng.accept(user, eid)
    env.eng.track_seen(call)
    return eid


def test_nobody_signed_in_gives_unstaffed_and_the_nobody_directive(env):
    r = env.trigger()
    assert (r.state, r.mode, r.directives) == ("unstaffed", "active", ("nobody",))
    assert env.keys() == ["nobody"]
    assert env.row() is None and env.eng.mode(CALL) == "active"


def test_outside_hours_with_somebody_signed_in_says_outside_hours(env):
    env.sign_in("u1")
    doc = doc_of(env.eng.routing())
    doc["queues"][0]["hours"] = {"mon": [["09:00", "10:00"]]}
    env.eng.save_routing(doc, actor="admin", reason="supervisor")
    assert env.trigger().directives == ("outside_hours",)


def test_one_agent_not_ready_queues_then_times_out_with_the_timeout_directive_and_mode_active(env):
    env.sign_in("u1", "not_ready", "break")
    r = env.trigger()
    assert (r.state, r.mode) == ("queued", "waiting")
    env.t += 181
    env.eng.tick()
    e = env.store.get(r.eid)
    assert (e.state, e.outcome) == ("returned", "timeout")
    assert env.keys() == ["queued", "timeout"] and env.eng.mode(CALL) == "active"


def test_ready_agent_is_offered_the_call_on_the_next_tick_and_reserved(env):
    env.sign_in("u1")
    r = env.trigger()
    env.eng.tick()
    e = env.store.get(r.eid)
    assert (e.state, e.offered_to, e.offer_expires) == ("offered", "u1", T0 + 20)
    assert env.store.presence("u1").state == "reserved"
    assert {"presence", "escalation"} <= {k for _, k, _ in env.sink.events}


def test_ring_expiry_makes_the_agent_not_ready_missed_offer_and_requeues(env):
    env.sign_in("u1")
    r = env.trigger()
    env.eng.tick()
    env.t += 21
    env.eng.tick()
    e, p = env.store.get(r.eid), env.store.presence("u1")
    assert (e.state, e.offered_to, e.declined_by) == ("queued", None, ("u1",))
    assert (p.state, p.reason) == ("not_ready", "missed_offer")


def test_heartbeat_returns_the_state_and_reason_after_the_update(env):
    assert env.eng.heartbeat("nobody") is None
    env.sign_in("u1")
    assert env.eng.heartbeat("u1") == ("ready", None)
    env.trigger()
    env.eng.tick()
    env.t += 21
    env.eng.tick()
    assert env.eng.heartbeat("u1") == ("not_ready", "missed_offer")


def test_decline_requeues_and_the_agent_is_not_offered_again(env):
    env.sign_in("u1")
    r = env.trigger()
    env.eng.tick()
    env.eng.decline("u1", r.eid)
    env.eng.tick()
    e = env.store.get(r.eid)
    assert (e.state, e.offered_to, e.declined_by) == ("queued", None, ("u1",))
    assert env.store.presence("u1").state == "ready"


def test_decline_by_someone_else_is_refused(env):
    env.sign_in("u1")
    env.sign_in("u2")
    r = env.trigger()
    env.eng.tick()
    with pytest.raises(EscalationRefused):
        env.eng.decline("u2", r.eid)
    assert env.store.get(r.eid).state == "offered"


def test_accept_without_media_hooks_is_refused_and_the_offer_goes_back_to_the_queue(tmp_path):
    env = Env(tmp_path / "n.db")
    env.sign_in("u1")
    r = env.trigger()
    env.eng.tick()
    with pytest.raises(MediaUnavailable):
        env.eng.accept("u1", r.eid)
    assert env.store.get(r.eid).state == "queued" and env.store.presence("u1").state == "ready"
    assert env.sink.kinds("escalation")[-1][2]["state"] == "queued"


def test_a_failing_mint_hook_is_refused_the_same_way(tmp_path):
    env = Env(tmp_path / "m.db", hooks=Hooks(fail_mint=True))
    env.sign_in("u1")
    r = env.trigger()
    env.eng.tick()
    with pytest.raises(MediaUnavailable):
        env.eng.accept("u1", r.eid)
    assert env.store.get(r.eid).state == "queued"


def test_accept_with_a_fake_hook_goes_connecting_then_live_on_track_seen(env):
    env.sign_in("u1")
    r = env.trigger()
    env.eng.tick()
    env.eng.accept("u1", r.eid)
    e = env.store.get(r.eid)
    assert (e.state, e.owner, e.connect_deadline) == ("connecting", "u1", T0 + 15)
    assert env.keys()[-1] == "accepted" and env.hooks.log == [("mint", CALL, "u1")]
    env.eng.track_seen(CALL)
    assert env.store.get(r.eid).state == "live" and env.eng.mode(CALL) == "passive"
    assert env.store.presence("u1").state == "on_call"
    assert env.hooks.log[-1] == ("live", CALL, "u1")


def test_connect_timeout_revokes_requeues_at_the_head_and_marks_connection_lost(env):
    env.sign_in("u1")
    r = env.trigger()
    env.eng.tick()
    env.eng.accept("u1", r.eid)
    env.t += 15
    env.eng.tick()
    e, p = env.store.get(r.eid), env.store.presence("u1")
    assert (e.state, e.owner, e.queued_at) == ("queued", None, T0)
    assert (p.state, p.reason) == ("not_ready", "connection_lost")
    assert env.hooks.log.count(("revoke", CALL, "u1")) == 1
    assert env.keys()[-1] == "reassure"


def test_cancel_returns_and_mode_is_active(env):
    env.sign_in("u1", "not_ready", "break")
    r = env.trigger()
    m = env.eng.cancel(CALL)
    assert (m.state, env.store.get(r.eid).outcome) == ("returned", "cancelled")
    assert env.eng.mode(CALL) == "active" and ("returned", CALL, "cancelled") in env.hooks.log


def test_call_end_closes_and_the_agent_goes_to_wrap_up_then_ready_when_saved(env):
    eid = to_live(env)
    env.eng.call_ended(CALL)
    assert (env.store.get(eid).state, env.store.get(eid).outcome) == ("closed", "call_ended")
    assert env.store.presence("u1").state == "wrap_up"
    env.eng.wrapup_saved("u1")
    assert env.store.presence("u1").state == "ready"


def test_call_end_with_nothing_open_is_a_no_op(env):
    assert env.eng.call_ended(CALL) is None


def beat_to(env, secs, user="u1"):
    for _ in range(int(secs // 10)):
        env.t += 10
        env.eng.heartbeat(user)
        env.eng.tick()


def test_wrap_up_expires_after_wrapup_s_with_one_extension(env):
    to_live(env)
    env.eng.hand_back(CALL)
    assert env.store.presence("u1").state == "wrap_up"
    beat_to(env, 100)
    env.eng.extend_wrapup("u1")
    with pytest.raises(EscalationRefused):
        env.eng.extend_wrapup("u1")
    beat_to(env, 130)
    assert env.store.presence("u1").state == "wrap_up"
    beat_to(env, 10)
    assert env.store.presence("u1").state == "ready"


def test_wrap_up_without_extension_ends_at_120_s(env):
    to_live(env)
    env.eng.hand_back(CALL)
    beat_to(env, 110)
    assert env.store.presence("u1").state == "wrap_up"
    beat_to(env, 10)
    assert env.store.presence("u1").state == "ready"


def test_heartbeat_silence_marks_connection_lost_and_a_later_heartbeat_does_not_make_the_agent_ready_again(env):
    env.sign_in("u1")
    env.t += HEARTBEAT_TTL + 1
    env.eng.tick()
    p = env.store.presence("u1")
    assert (p.state, p.reason) == ("not_ready", "connection_lost")
    env.eng.heartbeat("u1")
    assert env.store.presence("u1").state == "not_ready"
    env.sign_in("u1")
    assert env.store.presence("u1").state == "ready"


def test_second_trigger_raises_priority_and_never_makes_a_second_row(env):
    env.sign_in("u1", "not_ready", "break")
    a = env.trigger()
    b = env.trigger(trigger="ai_flag", reason="guard_flag")
    assert b.eid == a.eid and b.priority == "high" and a.priority == "normal"
    assert len(env.store.all_open()) == 1 and env.row().priority == "high"
    assert env.trigger(trigger="caller_request").priority == "high"


def test_after_returned_a_new_trigger_makes_a_new_row_and_the_old_stays(env):
    env.sign_in("u1", "not_ready", "break")
    a = env.trigger()
    env.eng.cancel(CALL)
    b = env.trigger()
    assert b.eid != a.eid and b.state == "queued"
    assert env.store.get(a.eid).state == "returned"


def test_attachment_over_12_kib_is_refused(env):
    with pytest.raises(EscalationRefused):
        env.eng.trigger(CALL, "front_door", "caller_request", "asked_for_person", attachment={"k": "x" * 13000})
    assert env.store.all_open() == []


def test_reassure_directive_every_45_seconds_while_queued_and_never_doubles_the_queued_line(env):
    env.sign_in("u1", "not_ready", "break")
    env.trigger()
    env.t += 44
    env.eng.tick()
    assert env.keys() == ["queued"]
    env.t += 1
    env.eng.tick()
    assert env.keys() == ["queued", "reassure"]
    env.eng.tick()
    assert env.keys() == ["queued", "reassure"]


def doc_of(r):
    return {"queues": [{"qid": q.qid, "name": q.name, "skills": list(q.skills), "hours": q.hours, "tz": q.tz,
                        "priority": q.priority, "ring_s": q.ring_s, "max_wait_s": q.max_wait_s,
                        "sl_target_s": q.sl_target_s, "wrapup_s": q.wrapup_s} for q in r.queues],
            "queue_map": dict(r.queue_map), "skill_fallback_s": r.skill_fallback_s}


def test_new_routing_applies_to_new_escalations_only(env):
    env.sign_in("u1", "not_ready", "break")
    old = env.trigger()
    doc = doc_of(env.eng.routing())
    doc["queues"][0]["max_wait_s"] = 300
    env.eng.save_routing(doc, actor="admin", reason="supervisor")
    new = env.trigger(CALL2)
    assert env.store.get(old.eid).snapshot.max_wait_s == 180 and env.store.get(old.eid).max_wait_at == T0 + 180
    assert env.store.get(new.eid).snapshot.max_wait_s == 300 and env.store.get(new.eid).max_wait_at == T0 + 300


def test_save_routing_logs_old_and_new_and_a_reason_code(env):
    doc = doc_of(env.eng.routing())
    doc["queues"][0]["ring_s"] = 30
    changes = env.eng.save_routing(doc, actor="admin", reason="supervisor")
    assert [(c.field, c.old, c.new) for c in changes] == [("queue.general.ring_s", 20, 30)]
    (ts, actor, field, old, new, reason), = env.store.changes()
    assert (ts, actor, field, old, new, reason) == (T0, "admin", "queue.general.ring_s", 20, 30, "supervisor")
    assert env.store.queue_for("front_door").changed_by == "admin"


def test_restart_resumes_every_open_state_and_fires_overdue_deadlines_on_the_first_tick(tmp_path):
    env = Env(tmp_path / "r.db", hooks=Hooks())
    env.sign_in("u1")
    a = env.trigger(CALL)
    env.eng.tick()
    env.sign_in("u2")
    b = env.trigger(CALL2)
    env.eng.tick()
    env.eng.accept("u2", b.eid)
    env.sign_in("u3")
    c = env.trigger(CALL3)
    env.eng.tick()
    env.eng.accept("u3", c.eid)
    env.eng.track_seen(CALL3)
    env.sign_in("u4", "not_ready", "break")
    d = env.trigger(CALL4)
    assert [env.store.get(x.eid).state for x in (a, b, c, d)] == ["offered", "connecting", "live", "queued"]
    env.conn.close()
    env.t += 100
    hooks2 = Hooks()
    env.hooks = hooks2
    env.open()
    env.eng.recover()
    assert env.eng.mode(CALL) == "waiting" and env.eng.mode(CALL3) == "passive"
    env.eng.tick()
    assert [env.store.get(x.eid).state for x in (a, b, c, d)] == ["queued", "queued", "live", "queued"]
    assert env.store.get(a.eid).declined_by == ("u1",)
    assert ("revoke", CALL2, "u2") in hooks2.log


def test_every_move_writes_one_event_and_one_audit_event(env):
    env.sign_in("u1")
    r = env.trigger()
    env.eng.tick()
    env.eng.decline("u1", r.eid)
    assert len(env.sink.kinds("escalation")) == 3 == len(env.audit)
    for _, _, payload in env.sink.kinds("escalation"):
        assert set(payload) == set(EscalationEvent.model_fields)
    a = env.audit[0]
    assert (a.action, a.reason, a.subject.identity, a.call_id) == ("escalation.move", "escalation queued",
                                                                  "callstate", CALL)
    assert [x.reason for x in env.audit] == ["escalation queued", "escalation offered", "escalation queued"]
    assert all(k in ("escalation", "presence", "queue") for _, k, _ in env.sink.events)


def test_every_state_has_a_registered_move_reason(env, monkeypatch, caplog):
    assert set(MOVE_REASON) == set(get_args(State)) and all(reasons.registered(v) for v in MOVE_REASON.values())
    monkeypatch.setenv("AUDIT_STRICT", "1")
    env.sign_in("u1")
    r = env.trigger()
    env.eng.tick()
    env.eng.accept("u1", r.eid)
    env.eng.track_seen(CALL)
    env.eng.hand_back(CALL)
    assert {a.reason for a in env.audit} >= {"escalation queued", "escalation offered", "escalation connecting", "escalation live",
                                              "escalation returned"}
    assert all(a.reason in MOVE_REASON.values() for a in env.audit) and "escalation audit failed" not in caplog.text


def test_a_rolled_back_move_emits_no_event_and_no_audit_row(tmp_path):
    sink = Sink()
    env = Env(tmp_path / "x.db", sink=sink)
    env.sign_in("u1")
    r = env.trigger()
    env.eng.tick()
    n, audits = len(env.audit), len(sink.events)
    sink.calls.clear()
    sink.fail_on = "escalation"
    with pytest.raises(EscalationUnavailable):
        env.eng.decline("u1", r.eid)
    assert sink.calls == ["append", "discard"]
    assert len(env.audit) == n and env.store.get(r.eid).state == "offered"
    assert env.store.presence("u1").state == "reserved"
    assert len(sink.events) == audits + 1


def test_events_are_published_after_the_commit_not_before(tmp_path):
    sink = Sink()
    env = Env(tmp_path / "o.db", sink=sink)
    env.conn.set_trace_callback(lambda s: sink.calls.append("commit") if s == "COMMIT" else None)
    sink.calls.clear()
    env.sign_in("u1", "not_ready", "break")
    env.trigger()
    calls = sink.calls
    assert calls.index("commit") > calls.index("append") and calls.index("publish") > max(
        i for i, c in enumerate(calls[:calls.index("publish")]) if c == "commit")
    for i, c in enumerate(calls):
        if c == "publish":
            assert calls[i - 1] == "commit"


def test_directives_have_a_per_call_sequence_and_a_reader_sees_each_once_after_the_last_seen_seq(env):
    env.sign_in("u1", "not_ready", "break")
    env.trigger(CALL)
    env.trigger(CALL2)
    env.t += 45
    env.eng.tick()
    first = env.eng.directives(CALL, 0)
    assert [(d.seq, d.key) for d in first] == [(1, "queued"), (2, "reassure")]
    assert [d.key for d in env.eng.directives(CALL, 1)] == ["reassure"]
    assert env.eng.directives(CALL, 2) == []
    assert [d.seq for d in env.eng.directives(CALL2, 0)] == [1, 2]


def test_mode_is_derived_from_the_escalation_state(env):
    assert env.eng.mode(CALL) == "active"
    env.sign_in("u1")
    env.trigger()
    assert env.eng.mode(CALL) == "waiting"
    env.eng.tick()
    assert env.eng.mode(CALL) == "waiting"
    env.eng.accept("u1", env.row().eid)
    assert env.eng.mode(CALL) == "waiting"
    env.eng.track_seen(CALL)
    assert env.eng.mode(CALL) == "passive"
    env.eng.hand_back(CALL)
    assert env.eng.mode(CALL) == "active"


def test_the_engine_never_holds_the_lock_while_calling_a_hook_that_blocks(env):
    gate, entered = threading.Event(), threading.Event()
    h = env.hooks

    def slow_revoke(call_id, user):
        entered.set()
        gate.wait(5)

    h.revoke_token = slow_revoke
    env.sign_in("u1")
    r = env.trigger()
    env.eng.tick()
    env.eng.accept("u1", r.eid)
    env.t += 15
    t = threading.Thread(target=env.eng.tick)
    t.start()
    assert entered.wait(5)
    probe = threading.Thread(target=lambda: env.eng.mode(CALL))
    probe.start()
    probe.join(2)
    assert not probe.is_alive() or pytest.fail("lock held during a blocking hook")
    gate.set()
    t.join(5)


def test_a_hook_exception_on_revoke_is_logged_by_class_and_the_move_still_commits(tmp_path, caplog):
    env = Env(tmp_path / "h.db", hooks=Hooks(fail_revoke=True))
    env.sign_in("u1")
    r = env.trigger()
    env.eng.tick()
    env.eng.accept("u1", r.eid)
    env.t += 15
    with caplog.at_level(logging.ERROR, logger="synapse.escalation"):
        env.eng.tick()
    assert env.store.get(r.eid).state == "queued"
    assert "RuntimeError" in caplog.text and "secret detail" not in caplog.text


def test_queue_view_for_an_agent_shows_counts_and_own_offers_only_and_for_a_supervisor_everything(env):
    env.sign_in("u1")
    env.sign_in("u2", "not_ready", "break")
    a = env.trigger(CALL)
    env.eng.tick()
    b = env.trigger(CALL2)
    env.t += 10
    v1, v2, sup = (env.eng.queue_view("agent", "u1"), env.eng.queue_view("agent", "u2"),
                   env.eng.queue_view("supervisor", "boss"))
    assert [(c.qid, c.queued, c.oldest_wait_s) for c in v1.counts] == [("general", 1, 10.0)]
    assert [e.eid for e in v1.escalations] == [a.eid]
    assert v2.escalations == () and v2.counts == v1.counts
    assert {e.eid for e in sup.escalations} == {a.eid, b.eid}


def chat_live(env, user="u1", call=CALL):
    env.sign_in(user)
    env.eng.trigger(call, "front_door", "caller_request", "asked_for_person", kind="chat")
    env.eng.tick()
    eid = env.store.open_escalation_of(call).eid
    env.eng.accept(user, eid)
    env.eng.track_seen(call)
    return eid


def test_chat_owner_silent_past_ttl_returns_to_ai_after_grace(env):
    eid = chat_live(env)
    env.t += HEARTBEAT_TTL + 1
    env.eng.tick()
    e = env.store.get(eid)
    assert (e.state, e.media_lost_since) == ("live", env.t)
    env.t += 20
    env.eng.tick()
    e = env.store.get(eid)
    assert (e.state, e.outcome) == ("returned", "media_lost") and env.keys()[-1] == "back_to_ai"
    moves = [(p["state"], p["reason"]) for _, _, p in env.sink.kinds("presence") if p["user"] == "u1"]
    assert moves[-2:] == [("wrap_up", None), ("not_ready", "connection_lost")]
    p = env.store.presence("u1")
    assert (p.state, p.reason) == ("not_ready", "connection_lost")


def test_heartbeat_inside_the_grace_clears_it(env):
    eid = chat_live(env)
    env.eng.leaving("u1", "p1")
    env.t += 2
    env.eng.heartbeat("u1", "p2")
    env.t += 25
    env.eng.tick()
    e = env.store.get(eid)
    assert (e.state, e.media_lost_since) == ("live", None)


def test_leaving_on_a_live_chat_returns_it_after_the_grace_and_keeps_on_call(env):
    eid = chat_live(env)
    env.t += 3
    env.eng.leaving("u1")
    assert env.store.get(eid).media_lost_since == env.t and env.store.presence("u1").state == "on_call"
    env.t += 20
    env.eng.tick()
    e = env.store.get(eid)
    assert (e.state, e.outcome) == ("returned", "media_lost") and env.keys()[-1] == "back_to_ai"


def test_voice_escalation_ignores_heartbeat_age(env):
    eid = to_live(env)
    env.t += HEARTBEAT_TTL + 1
    env.eng.tick()
    assert (env.store.get(eid).state, env.store.get(eid).media_lost_since) == ("live", None)
    lost = env.t
    env.eng.media_lost(CALL, lost)
    env.t += 1
    env.eng.heartbeat("u1")
    env.eng.tick()
    assert env.store.get(eid).media_lost_since == lost


def state_of(p):
    return (p.state, p.reason, p.since, p.wrapup_until, p.wrapup_extended)


def held_offer(env, user="u1", call=CALL):
    env.sign_in(user)
    r = env.eng.trigger(call, "front_door", "caller_request", "asked_for_person")
    env.eng.tick()
    assert env.store.get(r.eid).offered_to == user
    return r.eid


@pytest.mark.parametrize("mode", [0, 1, 2])
def test_reload_keeps_ready_and_the_held_offer_comes_back(env, mode):
    env.store.set_setting("routing_mode", mode)
    eid = held_offer(env)
    env.eng.leaving("u1", "p1")
    e = env.store.get(eid)
    assert (e.state, e.offered_to, e.declined_by) == ("queued", None, ())
    assert env.store.presence("u1").state == "ready"
    env.eng.tick()
    assert env.store.get(eid).state == "queued"
    env.t += 2
    env.eng.heartbeat("u1", "p2")
    env.eng.tick()
    assert env.store.get(eid).offered_to == "u1"
    env.t += 30
    env.eng.heartbeat("u1", "p2")
    env.eng.tick()
    assert env.store.presence("u1").reason != "connection_lost"


def test_leaving_twice_declines_the_held_offer_once(env):
    eid = held_offer(env)
    env.eng.leaving("u1", "p1")
    env.eng.leaving("u1", "p1")
    assert [p["state"] for c, _, p in env.sink.kinds("escalation") if p["eid"] == eid][-1:] == ["queued"]
    assert sum(1 for c, _, p in env.sink.kinds("escalation") if p["eid"] == eid and p["state"] == "queued") == 2


def test_a_left_user_gets_no_offer_for_the_heartbeat_ttl_then_the_expiry_sets_not_ready(env):
    env.sign_in("u1")
    env.eng.leaving("u1", "p1")
    env.t += 30
    r = env.trigger()
    env.t += HEARTBEAT_TTL - 31
    env.eng.tick()
    p = env.store.presence("u1")
    assert (p.state, p.left_at is not None, env.store.get(r.eid).state) == ("ready", True, "queued")
    env.t += 1
    env.eng.tick()
    p = env.store.presence("u1")
    assert (p.state, p.reason, p.left_at, p.left_pages) == ("not_ready", "connection_lost", None, ())
    assert env.store.get(r.eid).state == "queued"


def test_a_beat_from_the_page_that_left_is_ignored(env):
    env.sign_in("u1")
    env.eng.leaving("u1", "p1")
    env.t += 2
    env.eng.heartbeat("u1", "p1")
    env.t += HEARTBEAT_TTL - 2
    env.eng.tick()
    assert (env.store.presence("u1").state, env.store.presence("u1").reason) == ("not_ready", "connection_lost")


def test_two_tabs_leaving_in_turn_ignore_the_first_tabs_late_beat(env):
    eid = chat_live(env)
    env.eng.leaving("u1", "pa")
    env.t += 1
    env.eng.leaving("u1", "pb")
    env.t += 1
    env.eng.heartbeat("u1", "pa")
    env.t += 18
    env.eng.tick()
    assert env.store.get(eid).state == "returned"


def test_the_left_pages_are_capped_at_eight_newest_kept(env):
    env.sign_in("u1")
    for i in range(9):
        env.eng.leaving("u1", f"p{i}")
    assert env.store.presence("u1").left_pages == tuple(f"p{i}" for i in range(1, 9))
    env.eng.leaving("u1", "p8")
    assert env.store.presence("u1").left_pages == tuple(f"p{i}" for i in range(1, 9))
    env.t += 2
    env.eng.heartbeat("u1", "p1")
    assert env.store.presence("u1").left_at is not None
    env.eng.heartbeat("u1", "p0")
    assert (env.store.presence("u1").left_at, env.store.presence("u1").left_pages) == (None, ())


@pytest.mark.parametrize("page", ["p2", None], ids=["another-tab", "no-page"])
def test_a_beat_from_another_page_keeps_the_agent_ready(env, page):
    env.sign_in("u1")
    env.eng.leaving("u1", "p1")
    env.t += 2
    env.eng.heartbeat("u1", page)
    env.t += 30
    env.eng.tick()
    p = env.store.presence("u1")
    assert (p.state, p.left_at, p.left_pages) == ("ready", None, ())


def test_a_hand_move_after_leaving_clears_the_mark(env):
    env.sign_in("u1")
    env.eng.leaving("u1", "p1")
    env.t += 2
    env.sign_in("u1", "not_ready", "break")
    env.sign_in("u1")
    r = env.trigger()
    env.eng.tick()
    assert env.store.get(r.eid).offered_to == "u1"


def test_leaving_changes_no_state(env):
    env.sign_in("u1", "not_ready", "break")
    before = state_of(env.store.presence("u1"))
    env.eng.leaving("u1", "p1")
    env.t += HEARTBEAT_TTL - 1
    env.eng.tick()
    assert state_of(env.store.presence("u1")) == before


def test_the_chat_returns_after_the_grace_even_when_the_closing_page_beats_late(env):
    eid = chat_live(env)
    env.eng.leaving("u1", "p1")
    env.t += 2
    env.eng.heartbeat("u1", "p1")
    env.t += 18
    env.eng.tick()
    assert env.store.get(eid).state == "returned"


def test_one_agent_leaving_leaves_other_agents_chat_and_offer_alone(env):
    chat = chat_live(env, "bob", CALL)
    offer = held_offer(env, "carol", CALL2)
    env.sign_in("ann")
    env.eng.leaving("ann", "p1")
    assert env.store.get(chat).media_lost_since is None
    assert (env.store.get(offer).state, env.store.get(offer).offered_to) == ("offered", "carol")
    env.t += 20
    env.eng.heartbeat("bob")
    env.eng.heartbeat("carol")
    env.eng.tick()
    assert env.store.get(chat).state == "live"


def test_leaving_keeps_wrap_up(env):
    chat_live(env)
    env.eng.hand_back(CALL)
    p = env.store.presence("u1")
    assert p.state == "wrap_up"
    env.eng.leaving("u1", "p1")
    assert state_of(env.store.presence("u1")) == state_of(p)


def test_leaving_on_a_live_voice_call_changes_nothing(env):
    eid = to_live(env)
    before, p = env.store.get(eid), env.store.presence("u1")
    env.eng.leaving("u1", "p1")
    assert env.store.get(eid) == before and state_of(env.store.presence("u1")) == state_of(p)


def test_tick_is_idempotent_at_the_same_instant(env):
    env.sign_in("u1")
    env.trigger()
    env.t += 21
    env.eng.tick()
    env.t += 100
    assert env.eng.tick()
    n_events, n_audit = len(env.sink.events), len(env.audit)
    assert env.eng.tick() == []
    assert (len(env.sink.events), len(env.audit)) == (n_events, n_audit)


def test_media_lost_for_20_s_returns_the_call_to_the_ai_and_media_ok_cancels_it(env):
    eid = to_live(env)
    env.eng.media_lost(CALL, env.t)
    env.t += 19
    env.eng.tick()
    assert env.store.get(eid).state == "live"
    env.eng.media_ok(CALL)
    env.t += 100
    env.eng.heartbeat("u1")
    env.eng.tick()
    assert env.store.get(eid).state == "live"
    env.eng.media_lost(CALL, env.t)
    env.t += 20
    env.eng.heartbeat("u1")
    env.eng.tick()
    e = env.store.get(eid)
    assert (e.state, e.outcome) == ("returned", "media_lost") and env.keys()[-1] == "back_to_ai"
    assert env.store.presence("u1").state == "wrap_up"


def test_a_call_that_lost_its_media_keeps_the_wrap_up_open_until_a_note_is_saved(env):
    from synapse.escalation.engine import FORCED_NOTE_S
    eid = to_live(env)
    env.eng.media_lost(CALL, env.t)
    env.t += 20
    env.eng.heartbeat("u1")
    env.eng.tick()
    p = env.store.presence("u1")
    assert p.state == "wrap_up" and p.wrapup_until - env.t == max(env.store.get(eid).snapshot.wrapup_s, FORCED_NOTE_S)
    with pytest.raises(EscalationRefused, match="note_required"):
        env.eng.set_presence("u1", "ready")
    assert env.store.presence("u1").state == "wrap_up"
    assert env.eng.wrapup_saved("u1", "resolved")[0] == "ready"
    assert env.store.get(eid).outcome == "resolved"


def test_a_normal_hand_back_wrap_up_can_still_be_left_by_hand(env):
    to_live(env)
    env.eng.hand_back(CALL)
    assert env.store.presence("u1").state == "wrap_up"
    env.eng.set_presence("u1", "ready")
    assert env.store.presence("u1").state == "ready"


def test_take_over_changes_the_owner_and_the_old_agent_goes_to_wrap_up(env):
    eid = to_live(env)
    env.sign_in("u2")
    env.eng.take_over(CALL, "u2")
    e = env.store.get(eid)
    assert (e.state, e.owner) == ("live", "u2")
    assert (env.store.presence("u1").state, env.store.presence("u2").state) == ("wrap_up", "on_call")


def test_a_take_over_by_someone_with_no_presence_row_puts_them_on_call_and_into_wrap_up_at_the_end(env):
    eid = to_live(env)
    assert env.store.presence("sup") is None
    env.eng.take_over(CALL, "sup")
    assert (env.store.get(eid).owner, env.store.presence("sup").state, env.store.presence("u1").state) == ("sup", "on_call", "wrap_up")
    env.t += 1
    env.eng.hand_back(CALL)
    assert env.store.presence("sup").state == "wrap_up"
    env.eng.wrapup_saved("sup", "resolved")
    assert env.store.presence("sup").state == "offline"


def test_facts_name_the_open_row(env):
    assert env.eng.facts(CALL).state is None
    env.sign_in("u1", "not_ready", "break")
    r = env.trigger()
    f = env.eng.facts(CALL)
    assert (f.eid, f.state, f.priority) == (r.eid, "queued", "normal")


def test_a_skill_that_is_not_in_the_closed_list_is_refused(env):
    with pytest.raises(EscalationRefused, match="bad_skills"):
        env.sign_in("u1", skills=("cards", "no_such_skill"))
    assert env.store.presence("u1") is None
    env.sign_in("u1", skills=("cards", "lending"))


def test_a_presence_move_the_agent_may_not_make_is_refused(env):
    env.sign_in("u1")
    env.trigger()
    env.eng.tick()
    with pytest.raises(EscalationRefused):
        env.eng.set_presence("u1", "ready", None, skills=(), team="t1", display_name="u1")


def test_the_engine_applies_every_effect_in_the_machines_closed_set():
    from synapse.escalation.engine import EFFECT_HANDLERS
    assert set(EFFECT_HANDLERS) == machine.EFFECTS_NAMES


def test_events_payloads_hold_no_customer_id_or_free_text(env):
    env.sign_in("u1")
    env.trigger()
    env.eng.tick()
    for _, kind, payload in env.sink.events:
        assert all(isinstance(v, (str, int, float, type(None))) for v in payload.values())
    assert dataclasses.is_dataclass(env.eng.facts(CALL))


def test_an_eid_never_holds_a_run_of_eight_digits(monkeypatch):
    """The audit scan refuses a resource with 8 digits in a row (it looks like a card number): such an id made
    the accept's outcome row vanish about 1 time in 12."""
    from synapse.audit.row import AuditEvent, AuditRefused, SubjectRef, scan
    from synapse.escalation import engine
    draws = iter(["123456781234", "98765432abcd", "abcdef012345"])
    monkeypatch.setattr(engine.secrets, "token_hex", lambda n: next(draws))
    eid = engine._new_eid()
    assert eid == "abcdef012345"
    scan(AuditEvent(kind="outcome", action="staff.escalation_accept", decision="ok", rule_id="P4D", reason="ok",
                    subject=SubjectRef(identity="console", listener="internal"), resource=f"esc:{eid}"))
    with pytest.raises(AuditRefused):
        scan(AuditEvent(kind="outcome", action="staff.escalation_accept", decision="ok", rule_id="P4D", reason="ok",
                        subject=SubjectRef(identity="console", listener="internal"), resource="esc:123456781234"))


SPEC = Queue("spec", "Specialists", (), 0, 20, 300, 30, 60, "always", "UTC", "", 0.0)


def add_queue(env, q=SPEC):
    with env.store.tx():
        env.store.put_queues([*(x for x in env.store.queues() if x.qid != q.qid), q], env.store.queue_map())


def live_with_spec(env, attachment=None, bob="ready"):
    """ann live on a chat escalation of CALL in `general`; bob signed in; the `spec` queue exists."""
    add_queue(env)
    env.sign_in("ann")
    env.eng.trigger(CALL, "front_door", "caller_request", "asked_for_person", attachment=attachment, kind="chat")
    env.eng.tick()
    eid = env.row().eid
    env.eng.accept("ann", eid)
    env.eng.track_seen(CALL)
    env.sign_in("bob", bob, "break" if bob == "not_ready" else None)
    return eid


def dump(env):
    """Every stored escalation, presence and directive row, the audit rows and the hook calls: byte for byte."""
    q = lambda sql: env.conn.execute(sql).fetchall()
    return (q("SELECT * FROM escalations ORDER BY eid"), q("SELECT * FROM presence ORDER BY user"),
            q("SELECT * FROM directives ORDER BY seq"), list(env.audit), list(env.hooks.log))


def test_transfer_closes_old_opens_new_in_target_queue(env):
    eid = live_with_spec(env, attachment={"summary": "lost card", "verification": "voice verified"})
    m = env.eng.transfer("ann", eid, "spec")
    old, new = env.store.get(eid), env.store.get(m.eid)
    assert (old.state, old.outcome, old.owner, old.ended_at, old.qid) == ("closed", "transferred", "ann", T0, "general")
    assert (m.state, m.row, m.mode, m.directives) == ("queued", "R20", "waiting", ("transferred",))
    assert new.eid != eid and (new.call_id, new.qid, new.state, new.trigger) == (CALL, "spec", "queued", "transfer")
    assert (new.priority, new.reason, new.kind) == (old.priority, old.reason, "chat")
    assert new.declined_by == ("ann",)
    assert new.attachment == {"summary": "lost card", "verification": "voice verified", "transferred_from": "General",
                              "transfer_of": eid}
    assert (new.owner, new.accepted_at, new.live_at, new.ended_at, new.outcome) == (None, None, None, None, None)
    assert (new.snapshot.max_wait_s, new.max_wait_at, new.queued_at) == (300, T0 + 300, T0)
    assert env.eng.mode(CALL) == "waiting" and env.keys()[-1] == "transferred"
    assert env.store.last_final_owned_by("ann").eid == eid
    p = env.store.presence("ann")
    assert (p.state, p.wrapup_until) == ("wrap_up", T0 + 120)
    assert ("revoke", CALL, "ann") in env.hooks.log
    assert not any(h[0] == "returned" for h in env.hooks.log)
    assert [e.eid for e in env.store.all_open()] == [m.eid]


def test_a_transfer_without_an_attachment_still_names_the_old_queue(env):
    eid = live_with_spec(env)
    m = env.eng.transfer("ann", eid, "spec")
    assert env.store.get(m.eid).attachment == {"transferred_from": "General", "transfer_of": eid}


def test_transferring_person_is_never_offered_it_back(env):
    eid = live_with_spec(env)
    m = env.eng.transfer("ann", eid, "spec")
    env.sign_in("bob", "not_ready", "break")
    env.t += 1
    env.eng.wrapup_saved("ann", "transferred")
    assert env.store.presence("ann").state == "ready"
    env.eng.tick()
    assert (env.store.get(m.eid).state, env.store.get(m.eid).offered_to) == ("queued", None)
    env.sign_in("bob")
    env.eng.tick()
    assert (env.store.get(m.eid).state, env.store.get(m.eid).offered_to) == ("offered", "bob")


@pytest.mark.parametrize("case,code", [
    ("not_owner", "conflict"), ("no_row", "conflict"), ("unknown_queue", "bad_target"), ("same_queue", "bad_target"),
    ("closed_queue", "target_unavailable"), ("nobody_else", "target_unavailable"), ("other_left", "target_unavailable")])
def test_a_refused_transfer_changes_nothing(env, case, code):
    eid = live_with_spec(env)
    user, target = "ann", "spec"
    if case == "not_owner":
        user = "bob"
    elif case == "no_row":
        eid = "f" * 12
    elif case == "unknown_queue":
        target = "nope"
    elif case == "same_queue":
        target = "general"
    elif case == "closed_queue":
        add_queue(env, dataclasses.replace(SPEC, hours={"mon": [["09:00", "10:00"]]}))
    elif case == "nobody_else":
        env.sign_in("bob", "offline")
    elif case == "other_left":
        env.eng.leaving("bob")
    before, published = dump(env), env.sink.calls.count("publish")
    with pytest.raises(EscalationRefused) as ex:
        env.eng.transfer(user, eid, target)
    assert ex.value.code == code
    assert dump(env) == before and env.sink.calls.count("publish") == published


def test_transfer_while_connecting_is_a_conflict(env):
    add_queue(env)
    env.sign_in("ann")
    env.trigger()
    env.eng.tick()
    eid = env.row().eid
    env.eng.accept("ann", eid)
    env.sign_in("bob")
    before = dump(env)
    with pytest.raises(EscalationRefused) as ex:
        env.eng.transfer("ann", eid, "spec")
    assert ex.value.code == "conflict" and dump(env) == before


def test_transfer_is_one_transaction(env, monkeypatch):
    eid = live_with_spec(env)
    before = dump(env)
    real = env.store.put

    def put(e):
        if e.trigger == "transfer":
            raise EscalationUnavailable("boom")
        real(e)
    monkeypatch.setattr(env.store, "put", put)
    env.sink.calls.clear()
    with pytest.raises(EscalationUnavailable):
        env.eng.transfer("ann", eid, "spec")
    assert dump(env) == before and "publish" not in env.sink.calls and env.sink.calls[-1] == "discard"
    assert env.store.get(eid).state == "live" and env.store.presence("ann").state == "on_call"
    env.conn.close()
    env.open()
    assert [(e.eid, e.state) for e in env.store.all_open()] == [(eid, "live")]


def test_after_a_restart_the_transferred_call_has_exactly_one_open_row(env):
    m = env.eng.transfer("ann", live_with_spec(env), "spec")
    env.conn.close()
    env.open()
    assert [(e.eid, e.state, e.qid) for e in env.store.all_open()] == [(m.eid, "queued", "spec")]


def ticking(env):
    """Every clock read is later than the one before, as on a real clock: no two reads in one move are equal."""
    def clock():
        env.t += 0.001
        return env.t
    env.eng.clock = clock


def test_a_retried_transfer_answers_the_same_new_row_with_no_further_effect(env):
    eid = live_with_spec(env)
    ticking(env)
    m = env.eng.transfer("ann", eid, "spec")
    before = dump(env)
    again = env.eng.transfer("ann", eid, "spec")
    assert (again.eid, again.state, again.row) == (m.eid, "queued", "R20")
    assert dump(env) == before


def test_a_second_transfer_to_another_queue_is_a_conflict(env):
    eid = live_with_spec(env)
    ticking(env)
    env.eng.transfer("ann", eid, "spec")
    before = dump(env)
    with pytest.raises(EscalationRefused) as ex:
        env.eng.transfer("ann", eid, "general")
    assert ex.value.code == "conflict" and dump(env) == before


def end_by(env, how, m):
    """End the transfer's new row: the receiving person accepts and hands back, the customer hangs up, or the wait expires."""
    if how == "accept_end":
        env.eng.tick()
        assert env.store.get(m.eid).offered_to == "bob"
        env.eng.accept("bob", m.eid)
        env.eng.track_seen(CALL)
        env.eng.hand_back_by("bob", m.eid)
    elif how == "customer_end":
        env.eng.call_ended(CALL)
    else:
        env.sign_in("bob", "not_ready", "break")
        env.t += SPEC.max_wait_s + 1
        env.eng.tick()
    assert env.store.get(m.eid).state not in ("queued", "offered", "connecting", "live")


@pytest.mark.parametrize("how", ["accept_end", "customer_end", "expiry"])
def test_a_retry_after_the_new_row_ended_answers_transferred_with_no_further_effect(env, how):
    eid = live_with_spec(env)
    ticking(env)
    m = env.eng.transfer("ann", eid, "spec")
    end_by(env, how, m)
    before = dump(env)
    again = env.eng.transfer("ann", eid, "spec")
    assert (again.eid, again.state, again.row) == (eid, "transferred", "R20")
    assert dump(env) == before


@pytest.mark.parametrize("how", ["accept_end", "customer_end", "expiry"])
@pytest.mark.parametrize("user,qid", [("bob", "spec"), ("ann", "general"), ("sue", "spec")])
def test_after_the_new_row_ended_another_person_or_queue_is_still_a_conflict(env, how, user, qid):
    eid = live_with_spec(env)
    ticking(env)
    m = env.eng.transfer("ann", eid, "spec")
    end_by(env, how, m)
    before = dump(env)
    with pytest.raises(EscalationRefused) as ex:
        env.eng.transfer(user, eid, qid)
    assert ex.value.code == "conflict" and dump(env) == before


def test_two_transfers_at_once_make_exactly_one_new_row(env):
    eid = live_with_spec(env)
    ticking(env)
    barrier, got = threading.Barrier(2), []

    def go():
        barrier.wait()
        got.append(env.eng.transfer("ann", eid, "spec").eid)
    ts = [threading.Thread(target=go) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(got) == 2 and got[0] == got[1]
    assert [e.eid for e in env.store.all_open()] == got[:1]
    assert [a.reason for a in env.audit].count("escalation transferred") == 1


def test_another_person_cannot_replay_someone_elses_transfer(env):
    eid = live_with_spec(env)
    ticking(env)
    env.eng.transfer("ann", eid, "spec")
    before = dump(env)
    with pytest.raises(EscalationRefused) as ex:
        env.eng.transfer("bob", eid, "spec")
    assert ex.value.code == "conflict" and dump(env) == before


def test_the_wrap_up_writes_its_own_row_after_a_restart(env):
    env.sign_in("sue", "not_ready", "break")
    first = to_live(env, "ann")
    env.eng.hand_back(CALL)
    env.eng.wrapup_saved("ann", "callback_needed")
    second = take_live(env, "ann", CALL2)
    env.t += 1
    env.eng.take_over(CALL2, "sue")
    since = env.store.presence("ann").since
    env.conn.close()
    env.t += 1
    env.open()
    assert env.store.presence("ann").since == since == T0 + 2
    env.eng.wrapup_saved("ann", "resolved")
    assert (env.store.get(first).outcome, env.store.get(second).outcome) == ("callback_needed", None)
    assert env.store.presence("ann").state == "ready"


def test_the_transfer_spans_name_the_transfer_event(env, monkeypatch):
    from synapse.escalation import engine
    seen = []
    monkeypatch.setattr(engine, "emit_span", lambda name, attrs, call_id: seen.append((name, attrs)))
    eid = live_with_spec(env)
    seen.clear()
    env.eng.transfer("ann", eid, "spec")
    assert [(a["synapse.esc.event"], a["synapse.esc.state"]) for n, a in seen if n == "escalation.move"] == [
        ("Transfer", "closed"), ("Transfer", "queued")]


def take_live(env, user, call):
    env.t += 1
    env.trigger(call)
    env.eng.tick()
    eid = env.row(call).eid
    assert env.store.get(eid).offered_to == user
    env.eng.accept(user, eid)
    env.eng.track_seen(call)
    return eid


def test_a_takeover_wrap_up_never_rewrites_the_previous_call(env):
    env.sign_in("sue", "not_ready", "break")
    first = to_live(env, "ann")
    env.eng.hand_back(CALL)
    env.eng.wrapup_saved("ann", "callback_needed")
    second = take_live(env, "ann", CALL2)
    env.t += 1
    env.eng.take_over(CALL2, "sue")
    env.eng.wrapup_saved("ann", "resolved")
    assert env.store.get(first).outcome == "callback_needed"
    assert (env.store.get(second).owner, env.store.get(second).outcome) == ("sue", None)
    assert env.store.presence("ann").state == "ready"


def test_after_a_transfer_a_takeover_wrap_up_saves_and_says_transferred_only_for_the_transfer(env):
    old = live_with_spec(env)
    env.sign_in("sue", "not_ready", "break")
    env.eng.transfer("ann", old, "spec")
    env.sign_in("bob", "not_ready", "break")
    env.t += 1
    env.eng.wrapup_saved("ann", "transferred")
    take_live(env, "ann", CALL2)
    env.t += 1
    env.eng.take_over(CALL2, "sue")
    with pytest.raises(EscalationRefused) as ex:
        env.eng.wrapup_saved("ann", "transferred")
    assert ex.value.code == "invalid_disposition"
    env.eng.wrapup_saved("ann", "resolved")
    assert env.store.presence("ann").state == "ready" and env.store.get(old).outcome == "transferred"


def test_the_call_ending_after_a_transfer_closes_the_new_row_and_keeps_the_old_one(env):
    eid = live_with_spec(env)
    m = env.eng.transfer("ann", eid, "spec")
    env.eng.leaving("ann")
    env.eng.call_ended(CALL)
    assert (env.store.get(m.eid).state, env.store.get(m.eid).outcome) == ("closed", "call_ended")
    assert env.store.get(eid).outcome == "transferred" and env.store.all_open() == []
    assert env.store.presence("ann").state == "wrap_up"


def test_transfer_audits_escalation_transferred_once(env, monkeypatch, caplog):
    monkeypatch.setenv("AUDIT_STRICT", "1")
    eid = live_with_spec(env)
    n = len(env.audit)
    env.eng.transfer("ann", eid, "spec")
    assert [a.reason for a in env.audit[n:]] == ["escalation closed", "escalation queued", "escalation transferred"]
    assert all(a.call_id == CALL for a in env.audit[n:]) and "escalation audit failed" not in caplog.text
    assert reasons.registered("escalation transferred")


def take(env, user, eid):
    env.t += 1
    env.eng.tick()
    assert env.store.get(eid).offered_to == user
    env.eng.accept(user, eid)
    env.eng.track_seen(CALL)


def test_a_call_is_transferred_at_most_three_times(env):
    eid = live_with_spec(env)
    hops = [("ann", "spec", "bob"), ("bob", "general", "ann"), ("ann", "spec", "bob")]
    for user, target, nxt in hops:
        eid = env.eng.transfer(user, eid, target).eid
        env.t += 1
        env.eng.wrapup_saved(user, "transferred")
        take(env, nxt, eid)
    before = dump(env)
    with pytest.raises(EscalationRefused) as ex:
        env.eng.transfer("bob", eid, "general")
    assert ex.value.code == "transfer_limit" and dump(env) == before


def test_wrap_up_after_a_transfer_must_say_transferred(env):
    eid = live_with_spec(env)
    env.eng.transfer("ann", eid, "spec")
    with pytest.raises(EscalationRefused) as ex:
        env.eng.wrapup_saved("ann", "resolved")
    assert ex.value.code == "invalid_disposition"
    assert env.store.presence("ann").state == "wrap_up" and env.store.get(eid).outcome == "transferred"
    env.eng.wrapup_saved("ann", "transferred")
    assert env.store.presence("ann").state == "ready" and env.store.get(eid).outcome == "transferred"


def test_transferred_is_refused_on_a_call_that_was_not_transferred(env):
    eid = to_live(env)
    env.eng.hand_back(CALL)
    with pytest.raises(EscalationRefused) as ex:
        env.eng.wrapup_saved("u1", "transferred")
    assert ex.value.code == "invalid_disposition"
    assert env.store.presence("u1").state == "wrap_up" and env.store.get(eid).outcome == "handed_back"


def test_wrap_up_saved_with_no_disposition_keeps_the_transferred_outcome(env):
    eid = live_with_spec(env)
    env.eng.transfer("ann", eid, "spec")
    env.eng.wrapup_saved("ann")
    assert env.store.presence("ann").state == "ready" and env.store.get(eid).outcome == "transferred"


def expired(env, user="u1", call=CALL):
    """A live call handed back, then the wrap-up left to run out: the agent is ready again, the form still open."""
    eid = to_live(env, user, call)
    env.eng.hand_back(call)
    beat_to(env, 120, user)
    assert env.store.presence(user).state == "ready"
    return eid


def test_a_save_after_the_wrap_up_ran_out_records_the_disposition_and_leaves_presence_alone(env):
    eid = expired(env)
    env.sign_in("u1", "not_ready", "break")
    before = env.store.presence("u1")
    assert env.eng.wrapup_saved("u1", "callback_needed") == ("not_ready", eid)
    assert env.store.get(eid).outcome == "callback_needed"
    after = env.store.presence("u1")
    assert (after.state, after.reason, after.since) == (before.state, before.reason, before.since)


@pytest.mark.parametrize("leave", ["tick", "hand"])
@pytest.mark.parametrize("late", [0, 1])
def test_a_late_save_is_refused_once_the_bound_has_passed(env, leave, late):
    """The bound runs from the latest the wrap-up could run out: the call's end plus two wrap-up times (one extension)."""
    eid = to_live(env)
    env.eng.hand_back(CALL)
    if leave == "tick":
        beat_to(env, 120)
    else:
        env.sign_in("u1")
    e = env.store.get(eid)
    env.t = e.ended_at + 2 * e.snapshot.wrapup_s + _LATE_SAVE_S + late
    if late:
        with pytest.raises(EscalationRefused, match="not_in_wrap_up"):
            env.eng.wrapup_saved("u1", "resolved")
        assert env.store.get(eid).outcome == "handed_back"
    else:
        assert env.eng.wrapup_saved("u1", "resolved") == ("ready", eid)


def test_the_mark_survives_a_restart(env):
    eid = expired(env)
    env.conn.close()
    env.open()
    assert env.eng.wrapup_saved("u1", "resolved") == ("ready", eid) and env.store.get(eid).outcome == "resolved"


def test_a_late_save_counts_once(env):
    eid = expired(env)
    env.eng.wrapup_saved("u1", "resolved")
    with pytest.raises(EscalationRefused, match="not_in_wrap_up"):
        env.eng.wrapup_saved("u1", "no_answer")
    assert env.store.get(eid).outcome == "resolved"


def test_a_late_save_is_refused_once_another_call_is_accepted(env):
    eid = expired(env)
    env.trigger(CALL2)
    env.eng.tick()
    env.eng.accept("u1", env.store.open_escalation_of(CALL2).eid)
    with pytest.raises(EscalationRefused, match="not_in_wrap_up"):
        env.eng.wrapup_saved("u1", "resolved")
    assert env.store.get(eid).outcome == "handed_back"


def test_a_late_save_never_reaches_a_call_before_the_one_that_was_wrapped_up(env):
    first = expired(env)
    second = to_live(env, call=CALL2)
    env.t += 1
    env.eng.hand_back(CALL2)
    env.eng.wrapup_saved("u1", "resolved")
    with pytest.raises(EscalationRefused, match="not_in_wrap_up"):
        env.eng.wrapup_saved("u1", "no_answer")
    assert (env.store.get(first).outcome, env.store.get(second).outcome) == ("handed_back", "resolved")


@pytest.mark.parametrize("saved_in_time", [False, True])
def test_after_a_take_over_a_late_save_never_reaches_the_previous_call(env, saved_in_time):
    first = expired(env)
    to_live(env, call=CALL2)
    env.sign_in("u2")
    env.eng.take_over(CALL2, "u2")
    if saved_in_time:
        env.eng.wrapup_saved("u1", "resolved")
    else:
        beat_to(env, 120)
    with pytest.raises(EscalationRefused, match="not_in_wrap_up"):
        env.eng.wrapup_saved("u1", "no_answer")
    assert env.store.get(first).outcome == "handed_back"


@pytest.mark.parametrize("to", [("ready", None), ("not_ready", "break")])
def test_leaving_wrap_up_by_hand_still_lets_the_form_save(env, to):
    eid = to_live(env)
    env.eng.hand_back(CALL)
    env.sign_in("u1", *to)
    before = env.store.presence("u1")
    assert env.eng.wrapup_saved("u1", "callback_needed") == (to[0], eid)
    assert env.store.get(eid).outcome == "callback_needed"
    after = env.store.presence("u1")
    assert (after.state, after.reason, after.since) == (before.state, before.reason, before.since)
    with pytest.raises(EscalationRefused, match="not_in_wrap_up"):
        env.eng.wrapup_saved("u1", "no_answer")


def test_a_hand_move_that_is_not_out_of_wrap_up_keeps_no_mark(env):
    expired(env)
    env.eng.wrapup_saved("u1", "resolved")
    env.sign_in("u1", "not_ready", "break")
    with pytest.raises(EscalationRefused, match="not_in_wrap_up"):
        env.eng.wrapup_saved("u1", "no_answer")


@pytest.mark.parametrize("leave", ["tick", "hand"])
def test_a_supervisor_take_over_then_a_late_save_never_changes_the_agents_earlier_call(env, leave):
    first = to_live(env)
    env.eng.hand_back(CALL)
    env.eng.wrapup_saved("u1", "resolved")
    env.t += 1
    to_live(env, call=CALL2)
    env.eng.take_over(CALL2, "sup")
    assert env.store.presence("u1").state == "wrap_up"
    if leave == "tick":
        beat_to(env, 120)
    else:
        env.sign_in("u1")
    assert env.store.presence("u1").state != "wrap_up"
    with pytest.raises(EscalationRefused, match="not_in_wrap_up"):
        env.eng.wrapup_saved("u1", "no_answer")
    assert env.store.get(first).outcome == "resolved"
    assert env.store.presence("u1").wrapup_expired is None


def test_a_late_save_keeps_the_transferred_rule(env):
    eid = to_live(env)
    with env.store.tx():
        env.store.put_queues([*env.store.queues(), Queue("spec", "Specialists", (), 0, 20, 180, 30, 120, "always", "UTC", "", 0.0)],
                             env.store.queue_map())
    env.sign_in("u2")
    env.eng.transfer("u1", eid, "spec")
    beat_to(env, 120)
    assert env.store.presence("u1").state != "wrap_up"
    with pytest.raises(EscalationRefused, match="invalid_disposition"):
        env.eng.wrapup_saved("u1", "resolved")
    env.eng.wrapup_saved("u1", "transferred")
    assert env.store.get(eid).outcome == "transferred"


def test_a_take_over_names_the_taker_and_their_team_and_refreshes_a_stale_row(env):
    to_live(env)
    env.sign_in("sup", "offline")
    env.t += 3600
    env.eng.take_over(CALL, "sup", display_name="Sue", team="Cards")
    p = env.store.presence("sup")
    assert (p.state, p.display_name, p.team, p.last_heartbeat, p.left_at) == ("on_call", "Sue", "Cards", env.t, None)


def test_a_take_over_mints_the_takers_token_before_the_move_and_revokes_it_when_the_move_fails(env):
    to_live(env)
    env.eng.take_over(CALL, "sup")
    assert ("mint", CALL, "sup") in env.hooks.log
    env.hooks.log.clear()
    with pytest.raises(EscalationRefused):
        env.eng.take_over(CALL, "sup")
    assert env.hooks.log == []


def test_a_take_over_with_no_media_changes_nothing(tmp_path):
    env = Env(tmp_path / "e.db", hooks=Hooks(fail_mint=True))
    env.sign_in("u1")
    env.trigger()
    env.eng.tick()
    env.hooks.fail_mint = False
    env.eng.accept("u1", env.row().eid)
    env.eng.track_seen(CALL)
    env.hooks.fail_mint = True
    with pytest.raises(MediaUnavailable):
        env.eng.take_over(CALL, "sup")
    assert env.row().owner == "u1" and env.store.presence("sup") is None


@pytest.mark.parametrize("state", ["reserved", "on_call", "wrap_up"])
def test_a_busy_taker_is_refused_before_the_call_is_looked_at(env, state):
    to_live(env)
    to_live(env, "u2", CALL2)
    if state == "wrap_up":
        env.eng.hand_back(CALL2)
    elif state == "reserved":
        env.eng.hand_back(CALL2)
        env.eng.wrapup_saved("u2", "resolved")
        env.trigger(CALL3)
        env.eng.tick()
    assert env.store.presence("u2").state == state
    for call in (CALL, "f" * 32):
        with pytest.raises(EscalationRefused, match="taker_busy"):
            env.eng.take_over(call, "u2")
    assert env.row().owner == "u1"


def test_a_refused_take_over_leaves_no_presence_row(env):
    for call in ("f" * 32, CALL):
        with pytest.raises(EscalationRefused):
            env.eng.take_over(call, "sup")
        env.sign_in("u1", "not_ready", "break")
        env.trigger()
    assert env.store.presence("sup") is None


def test_a_taker_wrap_up_returns_them_offline_not_ready_for_offers(env):
    eid = to_live(env)
    env.eng.take_over(CALL, "sup")
    env.t += 1
    env.eng.hand_back(CALL)
    assert env.eng.wrapup_saved("sup", "resolved") == ("offline", eid)
    assert env.store.presence("sup").state == "offline"


def test_a_taker_wrap_up_that_runs_out_also_returns_them_offline(env):
    to_live(env)
    env.eng.take_over(CALL, "sup")
    env.t += 1
    env.eng.call_ended(CALL)
    beat_to(env, 200, "sup")
    assert env.store.presence("sup").state == "offline"


def test_a_transfer_after_a_take_over_does_not_carry_the_mark_to_the_next_person(env):
    live_with_spec(env)
    env.eng.take_over(CALL, "sup")
    assert env.row().attachment.get("taken_over") is True
    env.eng.transfer("sup", env.row().eid, "spec")
    assert env.row().qid == "spec" and "taken_over" not in env.row().attachment


def test_a_chat_taker_who_beats_keeps_the_call_past_the_ttl(env):
    eid = chat_live(env)
    env.eng.leaving("u1")
    env.eng.take_over(CALL, "sup")
    beat_to(env, 120, "sup")
    assert (env.store.get(eid).state, env.store.get(eid).owner) == ("live", "sup")


def test_a_chat_taker_who_never_beats_loses_the_call_to_the_ai(env):
    eid = chat_live(env)
    env.eng.take_over(CALL, "sup")
    for _ in range(12):
        env.t += 10
        env.eng.tick()
    assert (env.store.get(eid).state, env.store.get(eid).outcome) == ("returned", "media_lost")


def test_a_voice_taker_who_never_joins_the_room_hands_the_call_back_to_the_ai(env):
    eid = to_live(env)
    env.eng.take_over(CALL, "sup")
    env.t += 25
    env.eng.tick()
    assert (env.store.get(eid).state, env.store.get(eid).outcome) == ("returned", "media_lost")


def test_a_voice_taker_who_joins_keeps_the_call(env):
    eid = to_live(env)
    env.eng.take_over(CALL, "sup")
    env.t += 5
    env.eng.media_ok(CALL)
    env.t += 60
    env.eng.tick()
    assert env.store.get(eid).state == "live"


def test_a_take_over_whose_move_fails_revokes_the_token_and_writes_nothing(env):
    to_live(env)
    env.sink.fail_on = "escalation"
    with pytest.raises(EscalationUnavailable):
        env.eng.take_over(CALL, "sup", display_name="Sue", team="Cards")
    env.sink.fail_on = None
    assert env.hooks.log[-2:] == [("mint", CALL, "sup"), ("revoke", CALL, "sup")]
    assert env.row().owner == "u1" and env.store.presence("sup") is None and env.store.presence("u1").state == "on_call"
