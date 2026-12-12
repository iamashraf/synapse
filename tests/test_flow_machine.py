import dataclasses
import json

import pytest

from flow_fixtures import mutate
from synapse.flow import machine
from synapse.flow.machine import MAX_TRANSITIONS, Position, Refused, apply, deadline_in, due, start, turn

DOC = mutate()


def reason(fn, *args) -> str:
    with pytest.raises(Refused) as e:
        fn(*args)
    return e.value.reason


def test_start_is_at_start_step():
    pos = start(DOC, 100.0)
    assert (pos.step, pos.entered_at, pos.turns, pos.transitions, pos.effects_done) == ("front", 100.0, 0, 0, False)
    assert pos.deadline_at == 100.0 + 1800


def test_apply_follows_on():
    pos = apply(DOC, start(DOC, 0.0), "handoff_lost_card", 5.0)
    assert pos.step == "lost_card" and pos.entered_at == 5.0
    assert apply(DOC, pos, "confirm_request_freeze", 6.0).step == "freeze_confirm"


def test_apply_unknown_event_refused():
    assert reason(apply, DOC, start(DOC, 0.0), "yes", 1.0) == "event_not_in_step"


def test_apply_unknown_step_refused():
    assert reason(apply, DOC, dataclasses.replace(start(DOC, 0.0), step="ghost"), "ok", 1.0) == "unknown_step"
    assert reason(turn, DOC, dataclasses.replace(start(DOC, 0.0), step="ghost"), 1.0) == "unknown_step"


def test_apply_resets_turns_and_deadline():
    pos, _ = turn(DOC, start(DOC, 0.0), 1.0)
    pos = apply(DOC, pos, "handoff_lost_card", 10.0)
    freeze = apply(DOC, pos, "confirm_request_freeze", 20.0)
    assert pos.turns == 0 and pos.deadline_at == 10.0 + 1800
    assert freeze.deadline_at == 20.0 + 120
    assert not apply(DOC, dataclasses.replace(freeze, effects_done=True), "yes", 30.0).effects_done


def test_apply_increments_transitions():
    pos = start(DOC, 0.0)
    pos = apply(DOC, pos, "handoff_lost_card", 1.0)
    pos = apply(DOC, pos, "handoff_front_door", 2.0)
    assert pos.transitions == 2 and pos.step == "front"


def test_turn_counts_and_resets_deadline():
    pos, event = turn(DOC, start(DOC, 0.0), 50.0)
    assert (pos.turns, event, pos.deadline_at) == (1, None, 50.0 + 1800)
    assert pos.entered_at == 0.0 and pos.transitions == 0


def test_turn_past_max_turns_returns_max_turns_event():
    pos = start(DOC, 0.0)
    for i in range(200):
        pos, event = turn(DOC, pos, float(i))
        assert event is None
    pos, event = turn(DOC, pos, 300.0)
    assert (pos.turns, event) == (201, "max_turns")
    assert apply(DOC, pos, event, 301.0).step == "bye"


def test_turn_on_step_without_max_turns_just_counts():
    pos = apply(DOC, apply(DOC, start(DOC, 0.0), "handoff_lost_card", 1.0), "confirm_request_freeze", 2.0)
    assert turn(DOC, pos, 3.0)[0].turns == 1 and turn(DOC, pos, 3.0)[1] is None


def test_timeout_not_due_refused():
    assert reason(apply, DOC, start(DOC, 0.0), "timeout", 100.0) == "not_due"
    assert due(DOC, start(DOC, 0.0), 100.0) is None


def test_timeout_due_applies():
    pos = start(DOC, 0.0)
    assert due(DOC, pos, 1800.0) == "timeout" and due(DOC, pos, 2000.0) == "timeout"
    assert apply(DOC, pos, "timeout", 1800.0).step == "bye"


def test_timeout_within_half_second_grace_applies():
    pos = start(DOC, 0.0)
    assert apply(DOC, pos, "timeout", 1800.0 - 0.5).step == "bye"
    assert reason(apply, DOC, pos, "timeout", 1800.0 - 0.6) == "not_due"


def test_deadline_in():
    pos = start(DOC, 0.0)
    assert deadline_in(pos, 100.0) == 1700.0 and deadline_in(pos, 5000.0) == 0.0


def test_end_step_has_no_deadline_and_never_due():
    pos = apply(DOC, start(DOC, 0.0), "timeout", 1800.0)
    assert pos.step == "bye" and due(DOC, pos, 10**12) is None


def test_transition_cap_refuses():
    pos = dataclasses.replace(start(DOC, 0.0), transitions=MAX_TRANSITIONS - 1)
    pos = apply(DOC, pos, "handoff_lost_card", 1.0)
    assert pos.transitions == MAX_TRANSITIONS
    assert reason(apply, DOC, pos, "handoff_front_door", 2.0) == "too_many_transitions"


def test_position_is_json_round_trip():
    pos = apply(DOC, start(DOC, 1.5), "handoff_lost_card", 2.5)
    wire = json.dumps(dataclasses.asdict(pos), allow_nan=False)
    assert Position(**json.loads(wire)) == pos


def test_machine_is_pure():
    pos = start(DOC, 0.0)
    before = dataclasses.asdict(pos)
    apply(DOC, pos, "handoff_lost_card", 1.0)
    turn(DOC, pos, 1.0)
    assert dataclasses.asdict(pos) == before and machine.apply.__module__ == "synapse.flow.machine"


def test_a_zero_agent_cap_is_a_cap_not_no_cap():
    _, event = turn(DOC, start(DOC, 0.0), 1.0, cap=0)
    assert event == "max_turns"
