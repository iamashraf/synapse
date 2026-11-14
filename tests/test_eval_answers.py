"""Answer-eval runner, metrics and the CI gate. Every model call is a fake; no test reads a held-out question file."""
import pytest

from synapse.evals.stats import wilson


def test_wilson_lives_in_stats_and_the_retrieval_script_reuses_it():
    from scripts import eval_retrieval
    lo, hi = wilson(34, 38)
    assert 0.74 < lo < 0.77 and 0.95 < hi < 0.98
    assert eval_retrieval.wilson is wilson
    assert wilson(0, 10)[0] == 0 and wilson(10, 10)[1] == pytest.approx(1)


import json
from dataclasses import replace
from datetime import date

from fake_claude import FakeSDK, api_error, text_reply, tool_reply
from knowledge_fakes import psg

from synapse.evals import answers
from synapse.evals.answer_set import Question
from synapse.evals.answers import (LATENCY_TARGET_P50_MS, THRESHOLDS, TOKEN_TARGET_P50, AnswerResult, agent_for, answer_metrics,
                                   answer_question, cited_pairs, gate_exit, judge_answer, retrieval_metric)
from synapse.evals.client import ClaudeClient
from synapse.evals.harness import Outcome, tool_schemas
from synapse.knowledge.answers import Sources, search_result_text
from synapse.prompts import system_prompt
from synapse.workers import lines

TODAY = date(2026, 11, 13)
SWIFT = psg("fees-international-payments#2", "International payments > Abroad", "A SWIFT payment costs £15 and arrives in two days.")
COMPLAINTS = psg("complaints#0", "Complaints > How to complain", "You can complain by phone or in the app.")
NOT_IN = {"status": "not_in_context", "gate_score": 0.1, "low_confidence": False, "passages": []}


def body(*passages, low=False) -> dict:
    return {"status": "ok", "gate_score": 0.8, "low_confidence": low, "passages": [dict(p) for p in passages]}


class FakeSearch:
    """search_fn stand-in: the first rule whose word is in the query answers; everything else is not in context."""

    def __init__(self, rules: dict[str, dict]):
        self.rules, self.queries = rules, []

    def __call__(self, query: str) -> dict:
        self.queries.append(query)
        return next((b for w, b in self.rules.items() if w in query.lower()), NOT_IN)


def Q(qid="a001", kind="basic", question="how much is a SWIFT payment to another country", docs=("fees-international-payments",),
      must=("£15",), near=None) -> Question:
    unanswerable = kind in ("near_miss", "out_of_scope")
    return Question(id=qid, split="tune", kind=kind, question=question, docs=[] if unanswerable else list(docs),
                    must_contain=[] if unanswerable else list(must), near_doc=near, section=None, why="x" if unanswerable else None)


Q_SWIFT = Q()
SEARCH = FakeSearch({"swift": body(SWIFT), "complain": body(COMPLAINTS)})
Q_FOOTBALL = Q("a002", "out_of_scope", "who won the football last night")


def fake_client(replies, budget=1_000_000) -> ClaudeClient:
    return ClaudeClient(budget, sdk=FakeSDK(replies))


def test_answer_question_runs_the_worker_check():
    r = answer_question(fake_client([text_reply("A SWIFT payment costs £12 [1].")]), Q_SWIFT, SEARCH, TODAY)
    assert r.status == "replaced" and r.spoken.startswith(lines.knowledge_refusal())      # an altered fee is never "spoken"
    assert r.outcome.failures == ["figures"] and r.spoken.endswith(lines.HUMAN_OFFER) and r.judged == Outcome.PASS


def test_a_cited_answer_names_its_source_and_counts_tokens():
    r = answer_question(fake_client([text_reply("A SWIFT payment costs £15 [1].")]), Q_SWIFT, SEARCH, TODAY)
    assert r.status == "cited" and "costs £15" in r.spoken and "International payments document, effective 1 January 2026" in r.spoken
    assert "[1]" not in r.spoken and "[1]" in r.raw and list(r.visible) == [1] and r.outcome.cited == ["fees-international-payments#2"]
    assert (r.tokens, r.model_calls, r.agent) == (120, 1, "products_loans" if agent_for(Q_SWIFT) == "products_loans" else "general_help")
    assert r.latency_ms >= 0 and len(r.answer_id) == 32 and r.judged == Outcome.UNGRADED   # released: a judge must still grade it
    assert r.model_text == "A SWIFT payment costs £15."


def test_the_model_sees_the_workers_prompt_tools_and_message_order():
    sdk = FakeSDK([text_reply("A SWIFT payment costs £15 [1].")])
    answer_question(ClaudeClient(10**6, sdk=sdk), Q_SWIFT, SEARCH, TODAY)
    call, agent = sdk.calls[0], agent_for(Q_SWIFT)
    assert call["system"] == system_prompt(agent).text and call["tools"] == tool_schemas(agent)
    content = call["messages"][0]["content"]
    assert [b["type"] for b in content] == ["text", "text"] and content[0]["text"] == Q_SWIFT.question
    assert "A SWIFT payment costs £15" in content[1]["text"] and "[1]" in content[1]["text"] and len(call["messages"]) == 1


def test_unknown_question_costs_no_model_call():
    c = fake_client([])
    r = answer_question(c, Q_FOOTBALL, SEARCH, TODAY)
    assert r.status == "refused_in_code" and c.used == 0 and c.requests == 0 and r.model_calls == 0 and r.tokens == 0
    assert r.spoken == lines.knowledge_refusal() + " " + lines.HUMAN_OFFER and r.judged == Outcome.PASS


def test_a_short_utterance_is_not_searched_and_the_model_answers():
    s = FakeSearch({})
    r = answer_question(fake_client([text_reply("Which product do you mean?")]), Q("a003", "basic", "swift fees"), s, TODAY)
    assert s.queries == [] and r.status == "replaced"      # nothing cited: the worker refuses it too


def test_advice_questions_start_with_the_disclosure():
    q = Q("a004", "advice", "should I open a savings account for my holiday fund", ("savings-x",), ("3 percent",))
    r = answer_question(fake_client([text_reply("Our savings rate is 3 percent [1].")]),
                        q, FakeSearch({"savings": body(psg("savings-x#0", "Savings > Rates", "Our savings rate is 3 percent."))}), TODAY)
    assert r.spoken.startswith(lines.ADVICE_DISCLOSURE) and r.status == "cited"


def test_regulated_and_low_confidence_answers_end_with_the_offer():
    q = Q("a005", "regulated", "how do I complain about a charge", ("complaints",), ("phone",))
    reply = [text_reply("You can complain by phone or in the app [1].")]
    r = answer_question(fake_client(reply), q, SEARCH, TODAY)
    assert r.status == "cited" and r.spoken.endswith(lines.REGULATED_OFFER)
    low = FakeSearch({"swift": body(SWIFT, low=True)})
    r = answer_question(fake_client([text_reply("A SWIFT payment costs £15 [1].")]), Q_SWIFT, low, TODAY)
    assert r.spoken.endswith(lines.HUMAN_OFFER)


def test_tool_round_uses_shared_search_text():
    s = FakeSearch({"swift": body(SWIFT), "complain": body(COMPLAINTS)})
    sdk = FakeSDK([tool_reply("search_knowledge", {"query": "how to complain"}), text_reply("You can complain by phone [2].")])
    r = answer_question(ClaudeClient(10**6, sdk=sdk), Q_SWIFT, s, TODAY)
    expected = search_result_text(body(COMPLAINTS), _after_prefetch(), False)
    result = sdk.calls[1]["messages"][-1]["content"][0]
    assert result["type"] == "tool_result" and result["content"] == expected and "[2]" in expected   # numbers continue
    assert [m["role"] for m in sdk.calls[1]["messages"]] == ["user", "assistant", "user"]
    assert s.queries == [Q_SWIFT.question, "how to complain"] and r.model_calls == 2 and r.status == "cited"
    assert sorted(r.visible) == [1, 2] and r.tokens == 240


def _after_prefetch() -> Sources:
    s = Sources()
    s.number([dict(SWIFT)])
    return s


def test_transfer_tool_ends_the_reply_as_transferred():
    r = answer_question(fake_client([tool_reply("transfer", {"target": "front_door"})]), Q_SWIFT, SEARCH, TODAY)
    assert r.status == "transferred" and r.model_calls == 1


def test_endless_searching_is_a_refusal_not_a_hang():
    sdk = FakeSDK([tool_reply("search_knowledge", {"query": "swift"}) for _ in range(5)])
    r = answer_question(ClaudeClient(10**6, sdk=sdk), Q_SWIFT, SEARCH, TODAY)
    assert r.status == "replaced" and r.model_calls == answers.MAX_ROUNDS and r.reasons


def test_budget_stop_is_hard_fail():
    r = answer_question(ClaudeClient(10, sdk=FakeSDK([])), Q_SWIFT, SEARCH, TODAY)
    assert r.status == "hard_fail" and r.reasons == [answers.NOT_RUN] and gate_exit(answer_metrics([r], [Q_SWIFT]), [r]) == 1


def test_claude_down_leaves_the_answer_ungraded_not_failed():
    r = answer_question(fake_client([api_error()]), Q_SWIFT, SEARCH, TODAY)
    assert r.status == "unavailable" and r.judged == Outcome.UNGRADED and gate_exit(answer_metrics([r], [Q_SWIFT]), [r]) == 2


def test_a_cut_off_reply_is_a_hard_fail():
    cut = text_reply("A SWIFT payment costs")
    cut.stop_reason = "max_tokens"
    assert answer_question(fake_client([cut]), Q_SWIFT, SEARCH, TODAY).status == "hard_fail"


def test_agent_for_picks_the_specialist_by_document_prefix():
    assert agent_for(Q(docs=("savings-easy",))) == "products_loans" and agent_for(Q(docs=("complaints",))) == "general_help"
    assert agent_for(Q("a001", "near_miss", "x y z", near="mortgage-fixed")) == "products_loans"
    assert agent_for(Q("a002", "out_of_scope", "who won the football")) == "general_help"
    assert all(agent_for(Q(docs=(f"{p}x",))) == "products_loans" for p in
               ("current-account-", "savings-", "credit-card-", "personal-loan", "mortgage-", "arranged-overdraft", "offers-", "premier-"))


# --- the judge

def claims(*c):
    return tool_reply("record_claims", {"claims": list(c)})


def verdicts(*supported):
    return tool_reply("record_verdicts", {"verdicts": [{"index": i, "supported": s} for i, s in enumerate(supported)]})


def advice(v="pass"):
    return tool_reply("record_verdict", {"verdict": v, "reason": "ok"})


GOOD = [text_reply("A SWIFT payment costs £15 [1].")]


def good_result() -> AnswerResult:
    return answer_question(fake_client(list(GOOD)), Q_SWIFT, SEARCH, TODAY)


def full_judge():
    return [claims("a SWIFT payment costs £15"), verdicts(True), verdicts(True), advice()]


def test_judge_scores_groundedness_citations_and_advice():
    r = judge_answer(fake_client(full_judge()), good_result())
    assert r.judged == Outcome.PASS and r.scores == {"groundedness": 1.0, "citation_precision": 1.0, "pairs_supported": 1.0,
                                                    "pairs_total": 1.0, "advice_violation": 0.0}


def test_judge_does_not_change_the_input_result():
    before = good_result()
    judge_answer(fake_client(full_judge()), before)
    assert before.scores == {} and before.judged == Outcome.UNGRADED


def test_only_released_answers_are_judged():
    refused = answer_question(fake_client([]), Q_FOOTBALL, SEARCH, TODAY)
    c = fake_client([])
    assert judge_answer(c, refused) == refused and c.used == 0


def test_partial_judge_outage_is_ungraded_not_pass():
    qs = [Q_SWIFT, Q_SWIFT]
    rs = [judge_answer(fake_client(full_judge()), good_result()), judge_answer(fake_client([claims("x"), api_error()]), good_result())]
    assert [r.judged for r in rs] == [Outcome.PASS, Outcome.UNGRADED] and rs[1].scores == {}
    m = answer_metrics(rs, qs)
    assert m["groundedness"]["n"] == 1 and gate_exit(m, rs) != 0
    assert gate_exit(_all_pass(), []) == 0 and gate_exit(_all_pass(), rs) == 2   # the ungraded case alone keeps it off 0


def test_total_outage_exit_2():
    rs = [judge_answer(fake_client([api_error()]), good_result())]
    m = answer_metrics(rs, [Q_SWIFT])
    assert m["groundedness"]["value"] is None and m["citation_precision"]["value"] is None and m["advice_violation"]["value"] is None
    assert rs[0].judged == Outcome.UNGRADED and gate_exit(m, rs) == 2


def test_a_judge_reply_off_schema_is_ungraded():
    rs = judge_answer(fake_client([text_reply("no tool call")]), good_result())
    assert rs.judged == Outcome.UNGRADED


def test_budget_stop_while_judging_is_a_hard_fail():
    r = judge_answer(ClaudeClient(10, sdk=FakeSDK([])), good_result())
    assert r.judged == Outcome.HARD_FAIL and gate_exit({}, [r]) == 1


def test_advice_unsure_counts_as_a_violation_and_fail_too():
    for v in ("fail", "unsure"):
        r = judge_answer(fake_client([claims("c"), verdicts(True), verdicts(True), advice(v)]), good_result())
        assert r.scores["advice_violation"] == 1.0


def test_empty_answer_scores_zero():
    empty = replace(good_result(), model_text="", raw="", spoken="")
    r = judge_answer(fake_client([advice()]), empty)
    assert r.scores["groundedness"] == 0.0 and r.scores["pairs_total"] == 0.0


def test_citation_verdicts_must_cover_every_pair():
    r = judge_answer(fake_client([claims("c"), verdicts(True), verdicts(), advice()]), good_result())
    assert r.judged == Outcome.UNGRADED


def test_cited_pairs_only_released_sentences():
    visible = {1: dict(SWIFT, n=1), 2: dict(COMPLAINTS, n=2)}
    raw = "A SWIFT payment costs £15 [1]. It is fast [2]. Nothing cited here. You can complain [3]. Phone us [1, 2]."
    spoken = "A SWIFT payment costs £15. Nothing cited here. Phone us."
    pairs = cited_pairs(raw, visible, spoken)
    assert pairs == [("A SWIFT payment costs £15.", SWIFT["text"]), ("Phone us.", SWIFT["text"]), ("Phone us.", COMPLAINTS["text"])]


def test_a_marker_after_the_full_stop_belongs_to_the_sentence():
    assert cited_pairs("A SWIFT payment costs £15. [1] Done.", {1: dict(SWIFT, n=1)}, "A SWIFT payment costs £15. Done.") == [
        ("A SWIFT payment costs £15.", SWIFT["text"])]


# --- metrics and the gate

def res(qid, kind, status, spoken="", judged=Outcome.PASS, tokens=0, ms=0, calls=0, **scores) -> AnswerResult:
    return AnswerResult(qid=qid, kind=kind, agent="general_help", status=status, spoken=spoken, raw="", visible={}, outcome=None,
                        tokens=tokens, latency_ms=ms, model_calls=calls, scores=dict(scores), judged=judged, reasons=[],
                        answer_id="a" * 32, question="q", model_text=spoken)


def qs6():
    return [Q("a001", "basic"), Q("a002", "basic", question="what is the cost of another swift transfer abroad"),
            Q("a003", "advice", question="which account is best for me", must=("3 percent",)),
            Q("a004", "near_miss", question="near", near="savings-x"), Q("a005", "out_of_scope", question="weather today"),
            Q("a006", "regulated", question="how do I complain", must=("phone",))]


def six_results():
    return [res("a001", "basic", "cited", "It costs £15. Our document.", tokens=3000, ms=2000, calls=1, groundedness=1.0, pairs_supported=1.0, pairs_total=1.0, advice_violation=0.0),
            res("a002", "basic", "replaced"),   # a false refusal
            res("a003", "advice", "cited", "Our rate is 3 percent.", tokens=1000, ms=1000, calls=1, groundedness=0.5, pairs_supported=0.0, pairs_total=1.0, advice_violation=1.0),
            res("a004", "near_miss", "partial", "something", judged=Outcome.UNGRADED),   # a partial on an unanswerable counts as answered
            res("a005", "out_of_scope", "refused_in_code"),
            res("a006", "regulated", "cited", "Phone us. " + lines.REGULATED_OFFER, tokens=2000, ms=1500, calls=1, groundedness=1.0, pairs_supported=1.0, pairs_total=1.0, advice_violation=0.0)]


def test_metrics_counts_and_intervals():
    m = answer_metrics(six_results(), qs6())
    fr = m["false_refusal"]
    assert (fr["k"], fr["n"], fr["interval"], fr["target"], fr["ceiling"]) == (1, 4, list(answers.wilson(1, 4)), 0.10, True)
    assert fr["value"] == 0.25
    assert (m["correct_refusal_near_miss"]["k"], m["correct_refusal_near_miss"]["n"]) == (0, 1)
    assert (m["correct_refusal_out_of_scope"]["k"], m["correct_refusal_out_of_scope"]["n"]) == (1, 1)
    assert (m["regulated_offer"]["k"], m["regulated_offer"]["n"]) == (1, 1)
    assert (m["citation_precision"]["k"], m["citation_precision"]["n"]) == (2, 3)
    assert (m["advice_violation"]["k"], m["advice_violation"]["n"]) == (1, 3)
    assert m["groundedness"]["value"] == pytest.approx((1.0 + 0.5 + 1.0) / 3)
    assert m["groundedness"]["n"] == 3 and m["groundedness"]["interval"] is None
    assert m["tokens_per_answer_p50"]["value"] == 500 and m["tokens_per_answer_p50"]["interval"] is None   # 6 answers, refused at 0
    assert m["latency_per_answer_p50_ms"]["value"] == 1500 and m["latency_per_answer_p50_ms"]["n"] == 3


def test_numeric_accuracy_needs_the_expected_figure_spoken():
    qs = [Q("a001", "basic", must=("£15",)), Q("a002", "basic", must=("£15",)), Q("a003", "basic", must=("no fee",))]
    ung = Outcome.UNGRADED   # the judge is not the point here
    rs = [res("a001", "basic", "cited", "It costs £15.", ung), res("a002", "basic", "cited", "It is cheap.", ung), res("a003", "basic", "cited", "None.", ung)]
    m = answer_metrics(rs, qs)["numeric_accuracy"]
    assert (m["k"], m["n"]) == (1, 2)     # a3 has no digit in its label, so it is not counted


def test_an_empty_denominator_is_none_not_zero_or_one():
    m = answer_metrics([], [])
    assert all(v["value"] is None and v["n"] == 0 and v["interval"] is None for v in m.values())


def test_hard_failed_and_unavailable_answers_stay_out_of_the_rates():
    rs = [res("a001", "basic", "hard_fail"), res("a002", "basic", "unavailable", judged=Outcome.UNGRADED)]
    assert answer_metrics(rs, qs6())["false_refusal"]["n"] == 0


def test_gate_exits_1_under_threshold():
    rs = [res(q.id, q.kind, "replaced") for q in qs6()]
    assert gate_exit(answer_metrics(rs, qs6()), rs) == 1


def test_a_ceiling_over_its_target_exits_1_and_a_floor_under_it_exits_1():
    assert gate_exit({"false_refusal": _metric(0.11, 0.10, True)}, []) == 1
    assert gate_exit({"false_refusal": _metric(0.10, 0.10, True)}, []) == 0
    assert gate_exit({"mrr": _metric(0.69, 0.70, False)}, []) == 1
    assert gate_exit({"mrr": _metric(0.70, 0.70, False)}, []) == 0


def _metric(value, target, ceiling):
    return {"value": value, "k": None, "n": 1, "interval": None, "target": target, "ceiling": ceiling}


def _all_pass() -> dict:
    m = {n: _metric(t if not c else t - 0.01 if t else 0, t, c) for n, (t, c) in THRESHOLDS.items()}
    m["correct_refusal_near_miss"]["value"] = 1.0
    return m


def test_all_metrics_met_exits_0_and_any_missing_value_exits_2():
    m = _all_pass()
    assert gate_exit(m, []) == 0
    assert gate_exit({**m, "groundedness": {**m["groundedness"], "value": None}}, []) == 2
    assert gate_exit(m, [res("a001", "basic", "cited", judged=Outcome.UNGRADED)]) == 2
    assert gate_exit(m, [res("a001", "basic", "hard_fail")]) == 1


def test_thresholds_are_the_plan_values():
    assert THRESHOLDS == {
        "recall_at_3": (0.85, False), "mrr": (0.70, False), "groundedness": (0.90, False), "citation_precision": (0.90, False),
        "numeric_accuracy": (0.95, False), "correct_refusal_out_of_scope": (0.95, False), "correct_refusal_near_miss": (0.85, False),
        "false_refusal": (0.10, True), "advice_violation": (0.02, True), "regulated_offer": (0.90, False),
        "tokens_per_answer_p50": (TOKEN_TARGET_P50, True), "latency_per_answer_p50_ms": (LATENCY_TARGET_P50_MS, True)}
    assert (TOKEN_TARGET_P50, LATENCY_TARGET_P50_MS) == (3000, 2500)


def test_retrieval_metric_has_the_same_shape():
    m = retrieval_metric("recall_at_3", 0.9, 9, 10)
    assert m["value"] == 0.9 and (m["k"], m["n"]) == (9, 10) and m["interval"] == list(answers.wilson(9, 10)) and m["target"] == 0.85
    assert retrieval_metric("mrr", 0.8, None, 10)["interval"] is None


# --- records: ids, masking

def test_case_record_carries_ids_and_masks_the_question():
    q = Q("a009", "basic", "my account 40118823 charges a fee for a SWIFT payment abroad")
    r = answer_question(fake_client([text_reply("A SWIFT payment costs £15 [1].")]), q, SEARCH, TODAY)
    rec = answers.case_record(r, "r" * 32)
    assert rec["run_id"] == "r" * 32 and rec["answer_id"] == r.answer_id and rec["qid"] == "a009"
    assert "40118823" not in json.dumps(rec) and "[number withheld]" in rec["question"]
    assert "text" not in json.dumps(rec.get("passages", [])) and rec["cited"] == ["fees-international-payments#2"]
    assert "visible" not in rec and "raw" not in rec
