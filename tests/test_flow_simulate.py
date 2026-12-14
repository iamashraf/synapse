import time

import pytest

from flow_fixtures import doc_from, mutate
from synapse.flow import machine, simulate
from synapse.flow.catalogue import DEFAULT
from synapse.flow.simulate import PathLimitExceeded, all_paths, walk


def steps(d):
    return d["steps"]


def test_lost_card_flow_every_edge_has_a_witness():
    result = walk(mutate(), DEFAULT)
    assert result.issues == [] and result.edges_covered == result.edges


def test_walk_edge_counts():
    result = walk(mutate(), DEFAULT)
    assert (result.edges, result.edges_covered) == (12, 12)


def test_walk_flags_unreachable_edge():
    def f(d):
        steps(d)["orphan"] = {"type": "agent", "agent": "lost_card", "max_turns": 5, "timeout_s": 30,
                              "on": {"timeout": "bye", "max_turns": "bye"}}
    result = walk(mutate(f), DEFAULT)
    assert (result.edges, result.edges_covered) == (14, 12)
    assert [(i.code, i.step) for i in result.issues] == [("edge_unreachable", "orphan"), ("edge_unreachable", "orphan")]


def test_walk_flags_edge_to_a_missing_step():
    result = walk(mutate(lambda d: steps(d)["front"]["on"].update(timeout="ghost")), DEFAULT)
    assert ("edge_unreachable", "front") in [(i.code, i.step) for i in result.issues]


def test_walk_uses_machine_not_a_copy(monkeypatch):
    calls = []
    real = machine.apply
    monkeypatch.setattr(machine, "apply", lambda *a, **k: (calls.append(a[2]), real(*a, **k))[1])
    result = walk(mutate(), DEFAULT)
    assert result.edges_covered == 12 and len(calls) >= 12 and "timeout" in calls


def test_walk_flags_state_changing_action_entered_without_confirm():
    def f(d):
        steps(d)["act"] = {"type": "action", "action": "freeze_card", "timeout_s": 10,
                           "on": {"ok": "lost_card", "refused": "lost_card", "error": "lost_card"}}
        steps(d)["front"]["on"]["timeout"] = "act"
    codes = [i.code for i in walk(mutate(f), DEFAULT).issues]
    assert codes == ["action_entered_unconfirmed"]


def test_walk_flags_a_confirm_yes_that_enters_a_different_action():
    def f(d):
        steps(d)["act"] = {"type": "action", "action": "freeze_card", "timeout_s": 10,
                           "on": {"ok": "lost_card", "refused": "lost_card", "error": "lost_card"}}
        steps(d)["freeze_confirm"]["action"] = "report_lost"
        steps(d)["freeze_confirm"]["on"]["yes"] = "act"
    assert "action_entered_unconfirmed" in [i.code for i in walk(mutate(f), DEFAULT).issues]


def test_walk_accepts_state_changing_action_after_confirm_yes():
    def f(d):
        steps(d)["act"] = {"type": "action", "action": "freeze_card", "timeout_s": 10,
                           "on": {"ok": "lost_card", "refused": "lost_card", "error": "lost_card"}}
        steps(d)["freeze_confirm"]["on"]["yes"] = "act"
    assert walk(mutate(f), DEFAULT).issues == []


def test_walk_flags_events_the_type_cannot_emit():
    result = walk(mutate(lambda d: steps(d)["bye"].update(on={"ok": "bye"})), DEFAULT)
    assert [(i.code, i.step) for i in result.issues] == [("step_events_wrong", "bye")]


def test_walk_flags_missing_required_event_once_per_step():
    result = walk(mutate(lambda d: steps(d)["freeze_confirm"]["on"].pop("failed")), DEFAULT)
    assert [(i.code, i.step) for i in result.issues] == [("step_events_wrong", "freeze_confirm")]


def test_walk_cost_is_polynomial(clock_bound):
    d = {"schema": 1, "flow": "big", "start": "m0", "steps": {"bye": {"type": "end"}}}
    for i in range(39):
        nxt = f"m{i + 1}" if i < 38 else "bye"
        back = "m0" if i % 5 == 4 else f"m{max(i - 1, 0)}"
        d["steps"][f"m{i}"] = {"type": "collect", "slot": "choice", "prompt_line": "GREETING", "tries": 2, "timeout_s": 30,
                               "options": {"a": ["alpha"], "b": ["beta"]},
                               "on": {"choice_a": nxt, "choice_b": back, "unclear": nxt, "timeout": "bye"}}
    doc = doc_from(d)
    assert len(doc.steps) == 40
    t0 = time.perf_counter()
    result = walk(doc, DEFAULT)
    assert not clock_bound or time.perf_counter() - t0 < 2
    assert result.issues == [] and result.edges_covered == result.edges == 39 * 4


def small_flow():
    def f(d):
        steps(d).pop("freeze_confirm")
        steps(d)["lost_card"]["tools"] = ["list_cards", "recall_memory"]
        steps(d)["lost_card"]["on"] = {"handoff_front_door": "front", "timeout": "bye", "max_turns": "bye"}
    return mutate(f)


def test_all_paths_on_small_fixture_counts_paths():
    paths = all_paths(small_flow())
    assert sorted(paths) == sorted([("front", "bye"), ("front", "lost_card", "bye"), ("front", "lost_card", "front", "bye"),
                                    ("front", "lost_card", "front", "lost_card", "bye")])
    assert all(max(p.count(s) for s in p) <= 2 for p in paths)


def test_all_paths_limit_raises():
    with pytest.raises(PathLimitExceeded):
        all_paths(small_flow(), limit=2)
    assert len(all_paths(small_flow(), limit=4)) == 4


def test_all_paths_on_the_lost_card_flow_is_finite():
    paths = all_paths(mutate())
    assert ("front", "bye") in paths and ("front", "lost_card", "freeze_confirm", "lost_card", "bye") in paths
    assert all(p[0] == "front" and p[-1] == "bye" for p in paths)
    assert simulate.all_paths.__module__ == "synapse.flow.simulate"
