import random
from dataclasses import replace

from synapse.audit.reasons import check
from synapse.escalation import rules, scored
from synapse.escalation.scored import MIN_FINISHED, Weights
from test_escalation_router import NOW, agent, esc
from test_escalation_rules import users, with_skills


def done(owner, handle_s, n=MIN_FINISHED, qid="general", prefix="h"):
    return [replace(esc(eid=f"{prefix}{owner}{i}", qid=qid), state="closed", owner=owner, accepted_at=90.0,
                    live_at=100.0, ended_at=100.0 + handle_s) for i in range(n)]


def hist(**handle_s):
    return [r for u, s in handle_s.items() for r in done(u, s)]


def test_under_the_minimum_history_it_is_the_rules_order_and_says_so():
    agents = [agent("a", idle=500.0), agent("b", idle=100.0)]
    h = hist(a=60) + done("b", 600, n=MIN_FINISHED - 1)
    assert users(scored.rank(esc(), agents, {}, h, NOW)) == users(rules.rank(esc(), agents, {}, NOW)) == ["b", "a"]
    assert scored.choose(esc(), agents, {}, h, NOW).reason == "route history short no skill needed"


def test_with_enough_history_the_faster_agent_wins_at_equal_load():
    agents = [agent("a", idle=100.0), agent("b", idle=900.0)]  # rules alone would pick a (idle longest)
    r = scored.rank(esc(), agents, {}, hist(a=600, b=120), NOW)
    assert users(r) == ["b", "a"] and "avg 2 min on this queue" in r[0].reasons
    assert scored.choose(esc(), agents, {}, hist(a=600, b=120), NOW).reason == "route scored no skill needed"


def test_weights_change_the_order():
    agents = [agent("a"), agent("b")]
    h = hist(a=600, b=120)
    opens = {"b": 1}
    assert users(scored.rank(esc(), agents, opens, h, NOW)) == ["a", "b"]  # load counts more than speed by default
    assert users(scored.rank(esc(), agents, opens, h, NOW, Weights(load=0.0, idle=0.0, speed=1.0))) == ["b", "a"]


def test_history_of_other_queues_other_agents_and_unfinished_rows_does_not_count():
    agents = [agent("a"), agent("b")]
    h = done("a", 60, qid="other") + done("b", 60, n=MIN_FINISHED - 1) + [replace(r, ended_at=None) for r in done("b", 60, n=1, prefix="x")]
    assert scored.choose(esc(), agents, {}, h, NOW).reason == "route history short no skill needed"


def test_it_never_changes_who_is_eligible_and_skill_still_comes_first():
    e = with_skills(esc(queued_at=NOW - 61, declined=("d",)), ("cards",))
    agents = [agent("d", skills=("cards",)), agent("n", state="not_ready"), agent("slow", skills=("cards",)), agent("fast")]
    h = hist(d=60, n=60, slow=900, fast=60)
    r = scored.rank(e, agents, {}, h, NOW)
    assert users(r) == ["slow", "fast"] == users(rules.rank(e, agents, {}, NOW))


def test_same_input_same_order_whatever_the_input_order():
    agents = [agent(u, idle=float(i % 3)) for i, u in enumerate("abcdefg")]
    h = [r for i, u in enumerate("abcdefg") for r in done(u, 60 + 30 * (i % 4))]
    opens = {u: i % 2 for i, u in enumerate("abcdefg")}
    want = users(scored.rank(esc(), agents, opens, h, NOW))
    for seed in range(20):
        assert users(scored.rank(esc(), random.Random(seed).sample(agents, len(agents)), opens, h, NOW)) == want


def test_scores_fall_in_rank_order_and_reasons_are_at_most_three_short_strings():
    e = with_skills(esc(queued_at=NOW - 61), ("cards",))
    agents = [agent("a", skills=("cards",)), agent("b"), agent("c", skills=("cards",))]
    r = scored.rank(e, agents, {"a": 1}, hist(a=300, b=100, c=200), NOW)
    assert [c.score for c in r] == sorted((c.score for c in r), reverse=True)
    assert all(1 <= len(c.reasons) <= 3 and all(len(s) <= 40 for s in c.reasons) for c in r)


def test_choose_gives_a_registered_audit_reason_for_every_outcome():
    a = [agent("a")]
    got = [scored.choose(esc(), a, {}, hist(a=60), NOW), scored.choose(esc(), a, {}, [], NOW),
           scored.choose(esc(), [], {}, [], NOW)]
    assert [(c.agent_id, c.reason) for c in got] == [("a", "route scored no skill needed"), ("a", "route history short no skill needed"),
                                                     (None, "route no agent")]
    assert all(check(c.reason) == c.reason for c in got)


def bounced(owner, n=MIN_FINISHED):
    return [replace(r, state="returned") for r in done(owner, 10, n=n, prefix="r")]


def test_returned_calls_are_a_handoff_not_handled_work():
    agents = [agent("a"), agent("b")]
    # a bounces everything in 10 s: no handled rows, so the history is too short
    assert scored.choose(esc(), agents, {}, bounced("a") + done("b", 120), NOW).reason == "route history short no skill needed"
    # a's quick bounces do not make a look faster than b, who really handles in 120 s
    h = done("a", 600) + bounced("a", 100) + done("b", 120)
    assert users(scored.rank(esc(), agents, {}, h, NOW)) == ["b", "a"]


def test_calls_dropped_while_connecting_are_not_handled_work():
    dropped = [replace(r, live_at=None) for r in done("a", 5)]
    assert scored.choose(esc(), [agent("a")], {}, dropped, NOW).reason == "route history short no skill needed"


def test_a_short_history_of_an_ineligible_agent_does_not_switch_scoring_off():
    agents = [agent("a"), agent("b"), agent("new", state="not_ready")]
    assert scored.choose(esc(), agents, {}, hist(a=60, b=60), NOW).reason == "route scored no skill needed"


def test_idle_time_with_no_stamp_counts_longest_and_is_capped():
    only_idle = Weights(load=0.0, idle=1.0, speed=0.0)
    h = hist(a=60, z=60)
    assert users(scored.rank(esc(), [agent("a", idle=NOW - 100), agent("z", idle=None)], {}, h, NOW, only_idle)) == ["z", "a"]
    capped = [agent("a", idle=NOW - 3600), agent("z", idle=NOW - 5000)]  # both at the cap: a tie, so by name
    assert users(scored.rank(esc(), capped, {}, h, NOW, only_idle)) == ["a", "z"]


def test_every_composed_reason_is_registered():
    late = with_skills(esc(queued_at=NOW - 61), ("cards",))
    skilled = with_skills(esc(), ("cards",))
    cases = [(skilled, agent("a", skills=("cards",)), "skill match"), (late, agent("a"), "skill fallback"),
             (esc(), agent("a"), "no skill needed")]
    got = {scored.choose(e, [a], {}, h, NOW).reason for e, a, _ in cases for h in ([], hist(a=60))}
    want = {f"route {how} {what}" for _, _, what in cases for how in ("scored", "history short")}
    assert got == want and all(check(r) == r for r in got)


def test_handle_time_runs_from_live_not_from_accept():
    def rows(owner, accepted, end):
        return [replace(r, accepted_at=accepted, live_at=100.0, ended_at=end) for r in done(owner, 0)]
    h = rows("a", 0.0, 160.0) + rows("b", 90.0, 200.0)  # live to end: a 60 s, b 100 s (accept to end would say b is faster)
    assert users(scored.rank(esc(), [agent("a"), agent("b")], {}, h, NOW)) == ["a", "b"]


def test_a_row_that_ends_before_it_went_live_counts_as_zero_seconds():
    skewed = [replace(r, ended_at=r.live_at - 300.0) for r in done("a", 0)]  # unclamped: average -300 s divides by zero
    assert users(scored.rank(esc(), [agent("a"), agent("b")], {}, skewed + done("b", 120), NOW)) == ["a", "b"]
