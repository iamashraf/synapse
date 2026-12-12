import copy
from typing import get_args

from flow_fixtures import example_data, mutate
from synapse.flow.model import Step
from synapse.flow.validate import EVENTS_BY_TYPE, Issue, Report, validate_structure


def codes(doc) -> set[str]:
    return {i.code for i in validate_structure(doc)}


def steps(d):
    return d["steps"]


def menu(on: dict) -> dict:
    return {"type": "collect", "slot": "choice", "prompt_line": "GREETING", "tries": 2, "timeout_s": 30,
            "options": {"card": ["lost card"], "other": ["something else"]}, "on": on}


def test_example_has_no_issues():
    assert validate_structure(mutate()) == []
    assert Report(()).ok and not Report((Issue("x", None, "m"),)).ok


def test_start_missing():
    assert "start_missing" in codes(mutate(start="nowhere"))


def test_target_missing():
    got = validate_structure(mutate(lambda d: steps(d)["front"]["on"].update(timeout="ghost")))
    assert [(i.code, i.step) for i in got if i.code == "target_missing"] == [("target_missing", "front")]


def test_event_not_allowed_on_end():
    assert "event_not_allowed" in codes(mutate(lambda d: steps(d)["bye"].update(on={"ok": "bye"})))


def test_handoff_event_on_say_refused():
    def f(d):
        steps(d)["hello"] = {"type": "say", "line": "GREETING", "timeout_s": 10,
                             "on": {"ok": "front", "timeout": "bye", "handoff_lost_card": "lost_card"}}
        steps(d)["front"]["on"]["handoff_lost_card"] = "hello"
    got = validate_structure(mutate(f))
    assert any(i.code == "event_not_allowed" and i.step == "hello" for i in got)


def test_event_missing_timeout_on_agent():
    got = validate_structure(mutate(lambda d: steps(d)["front"]["on"].pop("timeout")))
    assert [(i.code, i.step) for i in got] == [("event_missing", "front")]


def test_event_missing_max_turns_on_agent():
    assert "event_missing" in codes(mutate(lambda d: steps(d)["front"]["on"].pop("max_turns")))


def test_event_missing_unclear_on_confirm():
    assert "event_missing" in codes(mutate(lambda d: steps(d)["freeze_confirm"]["on"].pop("unclear")))


def test_event_missing_failed_on_confirm():
    got = validate_structure(mutate(lambda d: steps(d)["freeze_confirm"]["on"].pop("failed")))
    assert any(i.code == "event_missing" and "failed" in i.message for i in got)


def test_choice_events_must_match_options():
    def f(d):
        steps(d)["menu"] = menu({"choice_card": "lost_card", "choice_other": "bye", "unclear": "bye",
                                 "timeout": "bye", "choice_ghost": "bye"})
        steps(d)["front"]["on"]["handoff_lost_card"] = "menu"
    got = validate_structure(mutate(f))
    assert [(i.code, i.step) for i in got] == [("event_not_allowed", "menu")]


def test_choice_event_missing_for_an_option():
    def f(d):
        steps(d)["menu"] = menu({"choice_card": "lost_card", "unclear": "bye", "timeout": "bye"})
        steps(d)["front"]["on"]["handoff_lost_card"] = "menu"
    got = validate_structure(mutate(f))
    assert any(i.code == "event_missing" and "choice_other" in i.message for i in got)


def test_too_many_events():
    def f(d):
        for i in range(10):
            steps(d)["front"]["on"][f"handoff_a{i}"] = "bye"
    assert "too_many_events" in codes(mutate(f))


def test_unreachable_step():
    got = validate_structure(mutate(lambda d: steps(d).update(orphan={"type": "end"})))
    assert [(i.code, i.step) for i in got] == [("unreachable", "orphan")]


def test_no_terminal():
    def f(d):
        steps(d).pop("bye")
        for s in ("front", "lost_card"):
            steps(d)[s]["on"].update(timeout="front", max_turns="front")
    got = codes(mutate(f))
    assert "no_terminal" in got and "no_exit" in got


def test_no_exit_dead_end_cycle():
    def f(d):
        steps(d)["front"]["on"].update(timeout="lost_card", max_turns="lost_card")
        steps(d)["lost_card"]["on"].update(timeout="front", max_turns="front")
    got = validate_structure(mutate(f))
    assert {i.step for i in got if i.code == "no_exit"} == {"front", "lost_card", "freeze_confirm"}
    assert "unreachable" in {i.code for i in got}


def test_cycle_of_confirm_and_action_unbounded():
    def f(d):
        steps(d)["freeze_confirm"]["on"].update(yes="do_it")
        steps(d)["do_it"] = {"type": "action", "action": "list_cards", "timeout_s": 10,
                             "on": {"ok": "freeze_confirm", "refused": "lost_card", "error": "lost_card"}}
    got = validate_structure(mutate(f))
    assert {i.step for i in got if i.code == "cycle_unbounded"} == {"freeze_confirm", "do_it"}


def test_cycle_through_agent_is_bounded():
    assert "cycle_unbounded" not in codes(mutate())


def test_self_loop():
    got = validate_structure(mutate(lambda d: steps(d)["freeze_confirm"]["on"].update(
        yes="freeze_confirm", no="freeze_confirm", unclear="freeze_confirm", failed="freeze_confirm",
        timeout="freeze_confirm")))
    assert "self_loop" in {i.code for i in got}


def test_every_issue_names_a_step_or_none():
    for fn in (lambda d: d.update(start="x"), lambda d: steps(d)["front"]["on"].update(timeout="ghost")):
        issues = validate_structure(mutate(fn))
        assert issues and all(i.step is None or i.step in example_data()["steps"] for i in issues)


def test_all_issues_reported_not_just_first():
    def f(d):
        steps(d)["front"]["on"].pop("timeout")
        steps(d)["freeze_confirm"]["on"].pop("failed")
        steps(d)["bye"]["on"] = {"ok": "bye"}
        steps(d).update(orphan={"type": "end"})
    assert codes(mutate(f)) >= {"event_missing", "event_not_allowed", "unreachable"}
    assert len(validate_structure(mutate(f))) >= 4


def test_validation_is_pure():
    doc = mutate(lambda d: steps(d)["front"]["on"].pop("timeout"))
    before = copy.deepcopy(doc.model_dump())
    first = validate_structure(doc)
    assert validate_structure(doc) == first and doc.model_dump() == before


def test_event_table_covers_every_step_type():
    types = {t.model_fields["type"].annotation.__args__[0] for t in get_args(get_args(Step)[0])}
    assert types == set(EVENTS_BY_TYPE)


def _menu_flow(labels: list[str]):
    options = {label: [f"say {label.replace('_', ' ')}"] for label in labels}

    def fn(d):
        step = menu({**{f"choice_{label}": "bye" for label in labels}, "unclear": "bye", "timeout": "bye"})
        step["options"] = options
        steps(d)["menu"] = step
        d["start"] = "menu"
    return mutate(fn)


def test_option_label_that_is_a_fixed_event_name_refused():
    for label in ("unclear", "timeout", "yes", "max_turns"):
        got = [i for i in validate_structure(_menu_flow([label, "card"])) if i.code == "option_label_reserved"]
        assert [i.step for i in got] == ["menu"], label


def test_ordinary_option_labels_pass():
    assert "option_label_reserved" not in codes(_menu_flow(["card", "other"]))


def test_cycle_of_say_and_action_unbounded():
    def f(d):
        steps(d)["do_it"] = {"type": "action", "action": "list_cards", "timeout_s": 10,
                             "on": {"ok": "ack", "refused": "lost_card", "error": "lost_card"}}
        steps(d)["ack"] = {"type": "say", "line": "GREETING", "timeout_s": 10, "on": {"ok": "do_it"}}
        steps(d)["freeze_confirm"]["on"].update(yes="do_it")
    got = validate_structure(mutate(f))
    assert {"do_it", "ack"} <= {i.step for i in got if i.code == "cycle_unbounded"}
