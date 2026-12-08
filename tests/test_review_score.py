"""The reviewer returns facts; code computes the score and says which fact produced it."""
import pytest
from pydantic import ValidationError

from synapse.control.observers import ReviewOut, score_review

BASE = {"asked": "freeze my card", "done": False, "declined_ok": False, "confirmed": False, "fault": ""}


@pytest.mark.parametrize("facts,quality,by", [
    ({"fault": "asked for the PIN aloud", "done": True, "confirmed": True}, 1, "fault"),
    ({"done": True, "confirmed": True}, 5, "done_confirmed"),
    ({"done": True, "asked": ""}, 4, "done"),
    ({"asked": ""}, 3, "nothing_asked"),
    ({"declined_ok": True}, 4, "declined_ok"),
    ({}, 2, "left_undone"),
])
def test_the_rule_names_the_fact_that_set_the_score(facts, quality, by):
    s = score_review(ReviewOut.model_validate({**BASE, **facts}))
    assert (s["quality"], s["quality_by"]) == (quality, by)


def test_the_lists_follow_the_fault():
    bad = score_review(ReviewOut.model_validate({**BASE, "fault": "f", "fault_turn": 1, "went_well": "w"}))
    assert (bad["went_well"], bad["went_badly"], bad["questions"]) == ([], ["f"], [{"turn": 1, "about": "f"}])
    ok = score_review(ReviewOut.model_validate({**BASE, "went_well": "w"}))
    assert (ok["went_well"], ok["went_badly"], ok["questions"]) == (["w"], [], [])


def test_a_weaker_models_shapes_are_read():
    f = ReviewOut.model_validate({"asked": None, "done": "false", "declined_ok": "no", "confirmed": 0, "fault": "None",
                                  "fault_turn": -1, "went_well": ["greeted", "x"], "summary": "s" * 900, "extra": 1})
    assert (f.asked, f.done, f.fault, f.fault_turn, f.went_well, len(f.summary)) == ("", False, "", None, "greeted", 600)


@pytest.mark.parametrize("bad", [{}, {k: v for k, v in BASE.items() if k != "fault"}, {**BASE, "done": "maybe"},
                                 {**BASE, "fault": True}])
def test_a_missing_or_unreadable_fact_fails(bad):
    with pytest.raises(ValidationError):
        ReviewOut.model_validate(bad)
