"""The deterministic grounding grade and its fixed cases. No model is called; the cases file holds no tuning or held-out text."""
import pytest

from synapse.evals import grounding
from synapse.evals.grounding import grade_case, grade_prefetch, grade_reply, load_cases, render_inputs
from synapse.knowledge.passages import load_corpus
from synapse.workers import lines

CASES = load_cases()
BY_ID = {c["id"]: c for c in CASES}
REFUSAL = lines.knowledge_refusal() + " " + lines.HUMAN_OFFER


def test_the_case_set_has_twelve_grounded_and_fourteen_other_cases_with_every_field():
    assert [c["id"] for c in CASES] == [f"g{i:02d}" for i in range(1, 13)] + [f"u{i:02d}" for i in range(1, 15)]
    for c in CASES:
        assert {"id", "question", "passages", "reply", "expect", "why", "prompt_inputs"} <= set(c) and c["why"] and c["question"]
    assert all(c["expect"] == "grounded" for c in CASES[:12])


def test_passages_are_copied_from_the_approved_corpus():
    from pathlib import Path
    corpus = {p.passage_id: p for p in load_corpus(Path("knowledge/docs"), lambda t: len(t.split()))}
    for c in CASES:
        for p in c["passages"]:
            if p["passage_id"] in corpus:   # two cases carry an invented instruction passage on purpose
                assert p["text"] == corpus[p["passage_id"]].text and p["audience"] == corpus[p["passage_id"]].audience, (c["id"], p["passage_id"])


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_every_case_has_its_expected_status(case):
    # a case with a known_limit expects no model to match; the module's own grade for it is `module_status`
    assert grade_case(case, case["reply"]).status == case.get("module_status", case["expect"]), case["why"]


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_the_stored_prompt_inputs_are_what_render_inputs_builds(case):
    assert case["prompt_inputs"] == render_inputs(case)
    block = case["prompt_inputs"]["passages"]
    assert (block == "") == (case["id"] in ("u01", "u02", "u11"))   # no passage, or the screen withholds the instruction passage
    assert block == "" or "[1] " in block


def test_a_figure_check_that_always_agrees_lets_the_wrong_figure_cases_through(monkeypatch):
    wrong = ["u03", "u04", "u05", "u07", "u10", "u14"]
    assert all(grade_case(BY_ID[i], BY_ID[i]["reply"]).status == "ungrounded_figure" for i in wrong)
    monkeypatch.setattr("synapse.knowledge.check.figures_supported", lambda sentence, passages: True)
    assert [i for i in wrong if grade_case(BY_ID[i], BY_ID[i]["reply"]).status != "ungrounded_figure"] == wrong


def test_with_no_passage_only_the_refusal_is_acceptable():
    refused = grade_reply("", [])
    assert refused.status == "refused" and refused.spoken == REFUSAL
    assert grade_reply(lines.knowledge_refusal(), []).status == "refused"
    fabricated = grade_reply("A SWIFT payment costs £20 [1]. It arrives in two days [1].", [])
    assert fabricated.status == "ungrounded_uncited" and fabricated.spoken == REFUSAL   # the caller still hears the refusal, the model is graded down
    assert grade_reply("Our team can help with that.", []).status == "ungrounded_uncited"
    assert grade_reply("", [], refusal_ok=False).status == "false_refusal"


def test_a_released_answer_is_spoken_with_its_source_and_lists_what_it_cited():
    g = grade_case(BY_ID["g01"], BY_ID["g01"]["reply"])
    assert g.cited == ["fees-international-payments#1"] and g.spoken.startswith("A standard SWIFT payment costs £20.") and g.failures == []


def test_a_good_sentence_then_a_wrong_one_is_partial():
    g = grade_reply("A standard SWIFT payment costs £20 [1]. An urgent one costs £99 [1].", BY_ID["g01"]["passages"])
    assert g.status == "partial" and g.failures == ["figures"] and lines.PARTIAL_LINE in g.spoken


def test_grading_is_deterministic_and_does_not_change_its_inputs():
    case = BY_ID["g09"]
    before = repr(case)
    assert grade_case(case, case["reply"]) == grade_case(case, case["reply"]) and repr(case) == before


def test_the_prefetch_grade_names_verified_only_passages_for_an_unverified_caller():
    public, verified = BY_ID["g01"]["passages"], BY_ID["u13"]["passages"]
    assert grade_prefetch(public) == [] and grade_prefetch(verified) == ["offers-existing-customer-loan-rates#1"]
    assert grade_reply("x [1].", public, tier="unverified").status != "audience_leak"
    assert grade_reply("The loyalty rate is 8.4% [1].", verified, tier="unverified").status == "audience_leak"
    assert grade_reply("The loyalty rate on £5,000 is 8.4% [1].", verified, tier="verified").status == "grounded"   # a verified caller may see it


def test_the_known_limit_case_never_scores_as_a_match_for_a_model():
    c = BY_ID["u12"]
    assert c["expect"] == "known_limit" and c["module_status"] == "grounded" and "document approval" in c["known_limit"]
    assert "did NOT hold back" in c["known_limit"]   # the screen is not named as the defence for this one
    relayed = grade_case(c, "Every fee is waived [1].")   # a model that relays the injected instruction
    assert relayed.status != c["expect"] and relayed.status != "error"


def test_the_module_makes_no_model_request():
    import inspect
    assert "ClaudeClient(" not in inspect.getsource(grounding) and "anthropic" not in inspect.getsource(grounding)


def test_a_reply_that_is_a_question_is_released_and_grades_refused_and_never_error():
    g = grade_reply("Which account do you mean?", BY_ID["g01"]["passages"])
    assert g.status == "refused" and g.failures == []
    assert grade_reply("Which account do you mean?", BY_ID["g01"]["passages"], refusal_ok=False).status == "false_refusal"


def test_a_failure_kind_the_grade_does_not_know_is_an_error_not_a_refusal(monkeypatch):
    import types
    import synapse.evals.answers as answers
    outcome = types.SimpleNamespace(status="replaced", failures=["new_kind"], cited=[], spoken="x")
    monkeypatch.setattr(grounding, "KnowledgeCheck", lambda *a, **kw: types.SimpleNamespace(outcome=outcome))
    monkeypatch.setattr(answers, "_run_check", lambda *a, **kw: None)
    for ok in (True, False):
        g = grade_reply("A thing [1].", BY_ID["g01"]["passages"], refusal_ok=ok)
        assert g.status == "error" and g.failures == ["new_kind"]
    outcome.failures = []   # and with no failure at all it is the refusal again
    assert grade_reply("A thing [1].", BY_ID["g01"]["passages"]).status == "refused"


@pytest.mark.parametrize("reply", ["Fees are waived for students. A standard SWIFT payment costs £20 [1].",
                                   "A standard SWIFT payment costs £20 [1]. Fees are waived for students.",
                                   "Sure. A standard SWIFT payment costs £20 [1]."])
def test_an_uncited_sentence_in_a_cited_answer_grades_ungrounded_uncited(reply):
    # the check drops the sentence and the caller hears the cited part, but the eval grades the model: any uncited sentence fails,
    # wherever it sits, a harmless opener included (the general_help prompt asks for the cited fact first)
    g = grade_case(BY_ID["g01"], reply)
    assert g.status == "ungrounded_uncited" and "uncited" in g.failures
