import random
from dataclasses import replace

from synapse.audit.reasons import check
from synapse.escalation.model import Snapshot
from synapse.escalation.router import pick_offers
from synapse.escalation.rules import choose, rank
from test_escalation_router import NOW, QS, agent, esc


def with_skills(e, skills, fallback_s=60):
    return replace(e, snapshot=Snapshot(20, 180, 30, 120, tuple(skills), fallback_s, True))


def users(ranked):
    return [c.agent_id for c in ranked]


def test_the_skilled_agent_comes_before_the_unskilled_one():
    e = with_skills(esc(queued_at=NOW - 10), ("cards",))
    r = rank(e, [agent("a", idle=1.0), agent("b", skills=("cards",), idle=900.0)], {}, NOW)
    assert users(r) == ["b"]  # before the fallback only the skilled agent is eligible


def test_after_the_fallback_the_unskilled_are_eligible_but_ranked_after_the_skilled():
    e = with_skills(esc(queued_at=NOW - 61), ("cards",))
    r = rank(e, [agent("a", idle=1.0), agent("b", skills=("cards",), idle=900.0)], {}, NOW)
    assert users(r) == ["b", "a"]
    assert r[0].reasons[0] == "has skill cards" and "skill fallback" in r[1].reasons


def test_fewer_open_calls_wins_then_longest_idle_then_name():
    e = esc()
    agents = [agent("a", idle=500.0), agent("b", idle=100.0), agent("c", idle=100.0)]
    assert users(rank(e, agents, {"a": 2, "b": 0, "c": 0}, NOW)) == ["b", "c", "a"]
    assert users(rank(e, agents, {}, NOW)) == ["b", "c", "a"]  # oldest idle stamp first (100, 100, 500); equal stamps by name


def test_never_ranks_a_declined_agent_or_one_who_is_not_ready_or_not_signed_in():
    e = esc(declined=("d",))
    agents = [agent("d"), agent("n", state="not_ready"), agent("s", hb=NOW - 100), agent("ok")]
    assert users(rank(e, agents, {}, NOW)) == ["ok"]


def test_no_idle_stamp_counts_as_idle_longest():
    assert users(rank(esc(), [agent("a", idle=50.0), agent("b", idle=None)], {}, NOW)) == ["b", "a"]


def test_same_input_same_order_whatever_the_input_order():
    e = with_skills(esc(queued_at=NOW - 61), ("cards",))
    agents = [agent(u, idle=float(i % 3), skills=("cards",) if i % 2 else ()) for i, u in enumerate("abcdefg")]
    opens = {u: i % 2 for i, u in enumerate("abcdefg")}
    want = users(rank(e, agents, opens, NOW))
    for seed in range(20):
        shuffled = random.Random(seed).sample(agents, len(agents))
        assert users(rank(e, shuffled, opens, NOW)) == want


def test_with_equal_load_the_order_is_the_one_pick_offers_gives():
    agents = [agent("a", idle=30.0), agent("b", idle=10.0), agent("c", idle=20.0)]
    e = esc()
    assert pick_offers([e], agents, QS, NOW, fallback_s=60) == [("e1", users(rank(e, agents, {}, NOW))[0])]


def test_scores_fall_in_rank_order_and_reasons_are_at_most_three_short_strings():
    e = with_skills(esc(), ("cards",))
    r = rank(e, [agent("a", skills=("cards",), idle=1.0), agent("b", skills=("cards",), idle=9.0)], {"a": 1}, NOW)
    assert [c.score for c in r] == sorted((c.score for c in r), reverse=True)
    assert all(1 <= len(c.reasons) <= 3 and all(len(s) <= 40 for s in c.reasons) for c in r)


def test_choose_gives_a_registered_audit_reason_for_every_outcome():
    skilled = with_skills(esc(), ("cards",))
    got = [choose(skilled, [agent("a", skills=("cards",))], {}, NOW),
           choose(with_skills(esc(queued_at=NOW - 61), ("cards",)), [agent("a")], {}, NOW),
           choose(esc(), [agent("a")], {}, NOW),
           choose(esc(), [], {}, NOW)]
    assert [(c.agent_id, c.reason) for c in got] == [("a", "route skill match"), ("a", "route skill fallback"),
                                                     ("a", "route no skill needed"), (None, "route no agent")]
    assert all(check(c.reason) == c.reason for c in got)  # registered, not replaced by "unregistered"


def test_skill_comes_before_open_calls():
    e = with_skills(esc(queued_at=NOW - 61), ("cards",))
    r = rank(e, [agent("a"), agent("b", skills=("cards",))], {"b": 1}, NOW)
    assert users(r) == ["b", "a"]


def test_the_fallback_starts_at_exactly_the_wait():
    skills = ("cards",)
    assert users(rank(with_skills(esc(queued_at=NOW - 60), skills), [agent("a")], {}, NOW)) == ["a"]
    assert users(rank(with_skills(esc(queued_at=NOW - 59), skills), [agent("a")], {}, NOW)) == []


def test_the_agent_must_cover_every_needed_skill_extra_skills_are_fine():
    e = with_skills(esc(queued_at=NOW - 10), ("cards", "disputes"))
    agents = [agent("one", skills=("cards",)), agent("both", skills=("cards", "disputes", "lending"))]
    assert users(rank(e, agents, {}, NOW)) == ["both"]
