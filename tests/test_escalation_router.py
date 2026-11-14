import random

from synapse.escalation.model import Escalation, Presence, Queue, Snapshot
from synapse.escalation.router import pick_offers

NOW = 1000.0
SNAP = Snapshot(20, 180, 30, 120, (), 60, True)


def esc(eid="e1", priority="normal", queued_at=900.0, qid="general", offered_to=None, declined=()):
    return Escalation(eid=eid, call_id="c" + eid, kind="voice", qid=qid, state="queued", priority=priority,
                      trigger="caller_request", reason="asked_for_person", queued_at=queued_at,
                      offered_to=offered_to, offer_expires=None, owner=None, accepted_at=None,
                      connect_deadline=None, live_at=None, ended_at=None, outcome=None,
                      declined_by=tuple(declined), attachment=None, snapshot=SNAP, max_wait_at=None,
                      last_directive_at=None, media_lost_since=None)


def agent(user="a", state="ready", idle=100.0, skills=(), hb=NOW - 5):
    return Presence(user=user, state=state, reason=None, since=0.0, last_heartbeat=hb, last_idle_at=idle,
                    skills=tuple(skills), team=None, display_name=user, wrapup_until=None, wrapup_extended=False)


def queue(qid="general", skills=(), priority=0, hours="always"):
    return Queue(qid=qid, name=qid, skills=tuple(skills), priority=priority, ring_s=20, max_wait_s=180,
                 sl_target_s=30, wrapup_s=120, hours=hours, tz="UTC", changed_by="x", changed_at=0.0)


QS = {"general": queue()}


def pick(escs, agents, queues=QS, now=NOW):
    return pick_offers(escs, agents, queues, now, fallback_s=60)


def test_oldest_of_the_highest_priority_goes_first():
    escs = [esc("old", queued_at=800.0), esc("hi", "high", queued_at=950.0), esc("older", queued_at=700.0)]
    assert pick(escs, [agent("a")]) == [("hi", "a")]
    assert pick(escs[::2], [agent("a")]) == [("older", "a")]


def test_eid_breaks_a_full_tie():
    assert pick([esc("b"), esc("a")], [agent("u")]) == [("a", "u")]


def test_longest_idle_ready_agent_is_chosen():
    ags = [agent("a", idle=300.0), agent("b", idle=100.0), agent("c", idle=100.0)]
    assert pick([esc()], ags) == [("e1", "b")]


def test_only_ready_agents_with_a_fresh_heartbeat_are_eligible():
    ags = [agent(s, state=s) for s in ("not_ready", "reserved", "on_call", "wrap_up", "offline")]
    ags.append(agent("stale", hb=NOW - 45))
    assert pick([esc()], ags) == []


def test_skills_must_cover_the_queue_before_the_fallback():
    qs = {"general": queue(skills=("cards",))}
    assert pick([esc(queued_at=NOW - 59)], [agent("a")], qs) == []


def test_after_the_fallback_any_ready_agent_qualifies():
    qs = {"general": queue(skills=("cards",))}
    assert pick([esc(queued_at=NOW - 60)], [agent("a")], qs) == [("e1", "a")]


def test_agent_with_extra_skills_still_qualifies():
    qs = {"general": queue(skills=("cards",))}
    ags = [agent("a", skills=("loans",)), agent("b", skills=("cards", "loans"), idle=500.0)]
    assert pick([esc(queued_at=NOW - 1)], ags, qs) == [("e1", "b")]


def test_a_declined_escalation_is_never_offered_to_that_agent_again():
    assert pick([esc(declined=("a",))], [agent("a")]) == []
    assert pick([esc(declined=("a",))], [agent("a"), agent("b", idle=900.0)]) == [("e1", "b")]


def test_one_offer_per_agent_per_pass_and_one_per_escalation():
    assert pick([esc("e2", queued_at=800.0), esc("e1", queued_at=900.0)], [agent("a")]) == [("e2", "a")]
    assert pick([esc()], [agent("a"), agent("b")]) == [("e1", "a")]


def test_two_agents_two_escalations_both_get_offers_in_priority_order():
    escs = [esc("n", queued_at=100.0), esc("h", "high", queued_at=900.0)]
    assert pick(escs, [agent("a", idle=1.0), agent("b", idle=2.0)]) == [("h", "a"), ("n", "b")]


def test_escalation_with_an_open_offer_is_skipped():
    assert pick([esc(offered_to="z")], [agent("a")]) == []


def test_no_agents_no_offers_and_no_error():
    assert pick([esc()], []) == []
    assert pick([], [agent()]) == []


def test_queue_priority_breaks_ties():
    qs = {"general": queue("general"), "vip": queue("vip", priority=5)}
    escs = [esc("g", qid="general", queued_at=100.0), esc("v", qid="vip", queued_at=900.0)]
    assert pick(escs, [agent("a")], qs) == [("v", "a")]
    # escalation priority still outranks the queue's
    escs = [esc("g", "high", qid="general"), esc("v", qid="vip")]
    assert pick(escs, [agent("a")], qs) == [("g", "a")]


def test_hours_are_the_snapshot_not_rechecked_here():
    # R2 decides hours at creation; a queue that has closed since must not strand a queued call.
    qs = {"general": queue(hours={"mon": [["00:00", "00:01"]]})}
    assert pick([esc()], [agent("a")], qs) == [("e1", "a")]


def test_router_is_pure_and_deterministic():
    escs = [esc(f"e{i}", "high" if i % 3 == 0 else "normal", queued_at=800.0 + i) for i in range(6)]
    ags = [agent(f"u{i}", idle=float(i % 3)) for i in range(4)]
    want = pick(escs, ags)
    assert len(want) == 4
    for seed in range(5):
        r = random.Random(seed)
        r.shuffle(escs)
        r.shuffle(ags)
        assert pick(escs, ags) == want
