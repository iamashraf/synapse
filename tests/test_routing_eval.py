"""The labelled front_door routing set and its offline accuracy scorer: predictions come from a function (a recorded
run, a stub), never from a model here."""
from synapse.evals.cases import load_cases
from synapse.evals.routing import routed_team, score


def test_the_routing_set_loads_on_the_case_schema_and_covers_every_team():
    cases = load_cases("front_door", set_name="routing")
    assert len(cases) >= 30
    teams = [c.expect_call.arguments["target"] for c in cases]
    assert {t: teams.count(t) for t in set(teams)} == {"lost_card": 11, "products_loans": 12, "general_help": 12}
    assert all(c.expect_call.name == "transfer" and c.text_before_call == "none" for c in cases)


def test_an_oracle_scores_one_and_a_constant_guess_scores_its_share():
    cases = load_cases("front_door", set_name="routing")
    perfect = score(cases, lambda c: c.expect_call.arguments["target"])
    assert perfect["accuracy"] == 1.0 and perfect["misses"] == [] and perfect["cases"] == len(cases)
    lazy = score(cases, lambda c: "general_help")
    assert lazy["per_team"] == {"general_help": 1.0, "lost_card": 0.0, "products_loans": 0.0}
    assert round(lazy["accuracy"], 3) == round(12 / len(cases), 3) and len(lazy["misses"]) == len(cases) - 12


def test_a_recorded_call_list_gives_the_team_or_none():
    assert routed_team([{"name": "transfer", "arguments": {"target": "lost_card", "reason": "caller_need"}}]) == "lost_card"
    assert routed_team([{"name": "check_verification", "arguments": {}},
                        {"name": "transfer", "arguments": {"target": "general_help"}}]) == "general_help"
    assert routed_team([{"name": "end_call", "arguments": {}}]) is None
    assert routed_team([]) is None


def test_an_empty_set_scores_zero():
    assert score([], lambda c: None) == {"cases": 0, "accuracy": 0.0, "per_team": {}, "misses": []}


def test_an_expected_call_grades_only_the_arguments_it_names():
    from synapse.evals.harness import _call_problems
    case = load_cases("front_door", set_name="routing")[0]
    want = case.expect_call.arguments["target"]
    assert _call_problems(case, [{"name": "transfer", "arguments": {"target": want, "reason": "caller_need"}}], [""]) == []
    assert _call_problems(case, [{"name": "transfer", "arguments": {"target": "general_help"}}], [""]) != []
