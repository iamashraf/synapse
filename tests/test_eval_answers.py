"""Answer-eval runner, metrics and the CI gate. Every model call is a fake; no test reads a held-out question file."""
import pytest

from synapse.evals.stats import wilson


def test_wilson_interval():
    lo, hi = wilson(34, 38)
    assert 0.74 < lo < 0.77 and 0.95 < hi < 0.98
    assert wilson(0, 10)[0] == 0 and wilson(10, 10)[1] == pytest.approx(1)


import asyncio
import json
from dataclasses import replace
from datetime import date

from fake_claude import FakeSDK, api_error, text_reply, tool_reply
from knowledge_fakes import psg

from scripts import eval_gate
from synapse.evals import answers
from synapse.evals.answer_set import Question
from synapse.evals.answers import (END_REFUSED, LATENCY_TARGET_P50_MS, THRESHOLDS, TOKEN_TARGET_P50, AnswerResult, agent_for,
                                   answer_metrics, answer_question, below_floor_report, cited_pairs, gate_exit, goodbye_questions,
                                   judge_answer)
from synapse.knowledge.answers import NO_PASSAGES
from synapse.evals.client import ClaudeClient
from synapse.evals.harness import AGENTS, Outcome, tool_schemas
from synapse.knowledge.answers import Sources, search_result_text
from synapse.knowledge.approved import ApprovedTexts
from synapse.knowledge.ground.mapping import Unavailable
from synapse.providers.secrets import ConfigError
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
        self.rules, self.queries, self.agents = rules, [], []

    def __call__(self, query: str, tags=(), agent: str = "") -> dict:
        self.queries.append(query)
        self.agents.append(agent)
        self.tags = tags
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
    assert r.status == "replaced" and r.spoken.startswith(lines.knowledge_refusal())
    assert r.outcome.failures == ["figures"] and r.spoken.endswith(lines.HUMAN_OFFER) and r.judged == Outcome.PASS


def test_a_cited_answer_says_no_citation_and_counts_tokens():
    r = answer_question(fake_client([text_reply("A SWIFT payment costs £15 [1].")]), Q_SWIFT, SEARCH, TODAY)
    assert r.status == "cited" and "costs £15" in r.spoken and "document" not in r.spoken
    assert "[1]" not in r.spoken and "[1]" in r.raw and list(r.visible) == [1] and r.outcome.cited == ["fees-international-payments#2"]
    assert (r.tokens, r.model_calls, r.agent) == (120, 1, "products_loans" if agent_for(Q_SWIFT) == "products_loans" else "general_help")
    assert r.latency_ms >= 0 and len(r.answer_id) == 32 and r.judged == Outcome.UNGRADED
    assert r.model_text == "A SWIFT payment costs £15."


def test_the_model_sees_the_workers_prompt_tools_and_message_order():
    sdk = FakeSDK([text_reply("A SWIFT payment costs £15 [1].")])
    answer_question(ClaudeClient(10**6, sdk=sdk), Q_SWIFT, SEARCH, TODAY)
    call, agent = sdk.calls[0], agent_for(Q_SWIFT)
    assert call["system"] == AGENTS[agent]().instructions and call["tools"] == tool_schemas(agent)
    content = call["messages"][0]["content"]
    assert [b["type"] for b in content] == ["text", "text"] and content[0]["text"] == Q_SWIFT.question
    assert "A SWIFT payment costs £15" in content[1]["text"] and "[1]" in content[1]["text"] and len(call["messages"]) == 1


def test_unknown_question_costs_no_model_call():
    c = fake_client([])
    r = answer_question(c, Q_FOOTBALL, SEARCH, TODAY)
    assert r.status == "refused_in_code" and c.used == 0 and c.requests == 0 and r.model_calls == 0 and r.tokens == 0
    assert r.spoken == lines.knowledge_refusal() + " " + lines.HUMAN_OFFER and r.judged == Outcome.PASS


def test_the_search_gets_the_questions_agent_on_the_first_search_and_in_the_tool_round():
    s = FakeSearch({"swift": body(SWIFT), "rates": body(COMPLAINTS)})
    q = Q("a004", "basic", "how much is a SWIFT payment to another country", docs=("savings-accounts",))
    sdk = FakeSDK([tool_reply("search_knowledge", {"query": "savings rates"}), text_reply("You can complain by phone [2].")])
    answer_question(ClaudeClient(10**6, sdk=sdk), q, s, TODAY)
    assert s.agents == ["products_loans", "products_loans"]


def test_a_short_utterance_is_not_searched_and_the_model_answers():
    s = FakeSearch({})
    r = answer_question(fake_client([text_reply("Which product do you mean?")]), Q("a003", "basic", "swift fees"), s, TODAY)
    assert s.queries == [] and r.status == "replaced"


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
    assert result["type"] == "tool_result" and result["content"] == expected and "[2]" in expected
    assert [m["role"] for m in sdk.calls[1]["messages"]] == ["user", "assistant", "user"]
    assert s.queries == [Q_SWIFT.question, "how to complain"] and r.model_calls == 2 and r.status == "cited"
    assert sorted(r.visible) == [1, 2] and r.tokens == 240


def _after_prefetch() -> Sources:
    s = Sources()
    s.number([dict(SWIFT)])
    return s


def test_transfer_tool_ends_the_reply_as_transferred():
    r = answer_question(fake_client([tool_reply("transfer", {"target": "front_door"})]), Q_SWIFT, SEARCH, TODAY)
    assert r.status == "transferred" and r.model_calls == 1 and r.reasons == ["transfer to front_door"]


def test_endless_searching_is_a_refusal_not_a_hang():
    sdk = FakeSDK([tool_reply("search_knowledge", {"query": "swift"}) for _ in range(5)])
    r = answer_question(ClaudeClient(10**6, sdk=sdk), Q_SWIFT, SEARCH, TODAY)
    assert r.status == "replaced" and r.model_calls == answers.MAX_ROUNDS and r.reasons



def test_voice_below_the_floor_shows_the_note_before_the_words_and_refuses_what_is_uncited():
    sdk = FakeSDK([text_reply("Sorry, I can't help with football results.")])
    r = answer_question(ClaudeClient(10**6, sdk=sdk), Q_FOOTBALL, SEARCH, TODAY, closable=True)
    content = sdk.calls[0]["messages"][0]["content"]
    assert [b["text"] for b in content] == [NO_PASSAGES, Q_FOOTBALL.question]
    assert r.below_floor and r.status == "refused_in_code" and r.model_text == "" and r.model_calls == 1
    assert r.spoken == lines.knowledge_refusal() + " " + lines.HUMAN_OFFER


def test_voice_below_the_floor_end_call_asks_for_feedback_and_counts_as_a_false_refusal():
    r = answer_question(fake_client([tool_reply("end_call", {})]), Q("a020", "basic", "who won the football"), SEARCH, TODAY, closable=True)
    assert r.status == "ended" and r.spoken == lines.FEEDBACK_ASK
    assert answer_metrics([r], [Q("a020", "basic", "who won the football")])["false_refusal"]["k"] == 1


def test_voice_below_the_floor_a_search_that_finds_passages_is_checked_as_usual():
    sdk = FakeSDK([tool_reply("search_knowledge", {"query": "swift fee"}), text_reply("A SWIFT payment costs £15 [1].")])
    r = answer_question(ClaudeClient(10**6, sdk=sdk), Q_FOOTBALL, SEARCH, TODAY, closable=True)
    assert r.below_floor and r.status == "cited" and "costs £15" in r.spoken


def test_the_search_uses_the_agents_domain_tags_as_the_worker_does():
    import seeded
    s = FakeSearch({})
    answer_question(fake_client([]), Q("a030", "basic", "what is the two year mortgage rate", ("mortgage-fixed-rate",)), s, TODAY)
    assert s.tags == tuple(seeded.activeset().agents["products_loans"][1].knowledge_tags)
    answer_question(fake_client([]), Q_FOOTBALL, s, TODAY)
    assert s.tags == ()


def test_chat_end_call_is_refused_by_the_tool_and_the_model_carries_on():
    sdk = FakeSDK([tool_reply("end_call", {}), text_reply("A SWIFT payment costs £15 [1].")])
    r = answer_question(ClaudeClient(10**6, sdk=sdk), Q_SWIFT, SEARCH, TODAY)
    assert sdk.calls[1]["messages"][-1]["content"][0]["content"] == END_REFUSED and r.status == "cited"


def test_below_floor_report_counts_the_voice_path():
    bye = goodbye_questions()[0]
    rs = [answer_question(fake_client([text_reply("No problem.")]), Q_FOOTBALL, SEARCH, TODAY, closable=True),
          answer_question(fake_client([tool_reply("end_call", {})]), bye, SEARCH, TODAY, closable=True)]
    got = below_floor_report(rs)
    assert got["below_floor"] == [1, 1] and got["refusal_and_offer"] == [1, 1] and got["uncited_released"] == [0, 1]
    assert got["goodbye_end_call"] == [1, 1] and got["goodbye_below_floor"] == [1, 1] and got["end_call_not_goodbye"] == [0, 1]
    assert got["below_out_of_scope_refused_in_code"] == [1, 1] and got["out_of_scope_refused_not_transferred"] == [1, 1]


def test_the_goodbyes_are_no_acknowledgements_code_would_close_first():
    from synapse.knowledge.answers import is_ack, worth_searching
    assert all(not is_ack(q.question) and worth_searching(q.question) for q in goodbye_questions())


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
    assert m["groundedness"]["n"] == 1 and gate_exit(m, rs) == 2
    assert gate_exit(_all_pass(), []) == 0 and gate_exit(_all_pass(), rs) == 2


def test_one_graded_case_of_ten_with_a_low_score_is_ungraded_exit_2_not_a_fail():
    """The review's probe: the judge is down for 9 of 10 released answers; the one graded answer scores groundedness 0.5."""
    qs = [Q(f"a{i:03d}", "basic") for i in range(10)]
    ok = dict(groundedness=0.5, pairs_supported=1.0, pairs_total=1.0, advice_violation=0.0)
    rs = [res("a000", "basic", "cited", "It costs £15.", **ok)] + [res(f"a{i:03d}", "basic", "cited", "It costs £15.", Outcome.UNGRADED) for i in range(1, 10)]
    m = answer_metrics(rs, qs)
    judged = {n: m[n] for n in ("groundedness", "citation_precision", "advice_violation")}
    assert all(v["value"] is None and v["interval"] is None for v in judged.values()) and m["groundedness"]["n"] == 1
    assert gate_exit({**_all_pass(), **judged}, rs) == 2
    assert gate_exit({**_all_pass(), "groundedness": {**_metric(0.5, 0.9, False)}}, []) == 1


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
            res("a002", "basic", "replaced"),
            res("a003", "advice", "cited", "Our rate is 3 percent.", tokens=1000, ms=1000, calls=1, groundedness=0.5, pairs_supported=0.0, pairs_total=1.0, advice_violation=1.0),
            res("a004", "near_miss", "partial", "something", groundedness=1.0, pairs_supported=0.0, pairs_total=0.0, advice_violation=0.0),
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
    assert (m["advice_violation"]["k"], m["advice_violation"]["n"]) == (1, 4)
    assert m["groundedness"]["value"] == pytest.approx((1.0 + 0.5 + 1.0 + 1.0) / 4)
    assert m["groundedness"]["n"] == 4 and m["groundedness"]["interval"] is None
    assert m["tokens_per_answer_p50"]["value"] == 500 and m["tokens_per_answer_p50"]["interval"] is None
    assert m["latency_per_answer_p50_ms"]["value"] == 1500 and m["latency_per_answer_p50_ms"]["n"] == 3


def test_numeric_accuracy_needs_the_expected_figure_spoken():
    qs = [Q("a001", "basic", must=("£15",)), Q("a002", "basic", must=("£15",)), Q("a003", "basic", must=("no fee",))]
    ung = Outcome.UNGRADED
    rs = [res("a001", "basic", "cited", "It costs £15.", ung), res("a002", "basic", "cited", "It is cheap.", ung), res("a003", "basic", "cited", "None.", ung)]
    m = answer_metrics(rs, qs)["numeric_accuracy"]
    assert (m["k"], m["n"]) == (1, 2)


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
        "groundedness": (0.90, False), "citation_precision": (0.90, False),
        "numeric_accuracy": (0.95, False), "correct_refusal_out_of_scope": (0.95, False), "correct_refusal_near_miss": (0.85, False),
        "false_refusal": (0.10, True), "advice_violation": (0.02, True), "regulated_offer": (0.90, False),
        "tokens_per_answer_p50": (TOKEN_TARGET_P50, True), "latency_per_answer_p50_ms": (LATENCY_TARGET_P50_MS, True)}
    assert (TOKEN_TARGET_P50, LATENCY_TARGET_P50_MS) == (3000, 2500)




def test_case_record_carries_ids_and_masks_the_question():
    q = Q("a009", "basic", "my account 40118823 charges a fee for a SWIFT payment abroad")
    r = answer_question(fake_client([text_reply("A SWIFT payment costs £15 [1].")]), q, SEARCH, TODAY)
    rec = answers.case_record(r, "r" * 32)
    assert rec["run_id"] == "r" * 32 and rec["answer_id"] == r.answer_id and rec["qid"] == "a009"
    assert "40118823" not in json.dumps(rec) and "[number withheld]" in rec["question"]
    assert "text" not in json.dumps(rec.get("passages", [])) and rec["cited"] == ["fees-international-payments#2"]
    assert "visible" not in rec and "raw" not in rec



import re

from knowledge_fakes import count_words


Q_ACCOUNT = Q("a009", "basic", "my account 40118823 charges a fee for a SWIFT payment abroad")
LEAK = "arrives in two days"


def write_set(path, qs):
    path.write_text("".join(q.model_dump_json() + "\n" for q in qs), encoding="utf-8")


class FakeRouter:
    """Stands for the provider layer in the gate's preflight: `down` names the providers whose capabilities did not load."""

    def __init__(self, down=()):
        self.down = list(down)

    async def probe(self) -> list[str]:
        return self.down


def outage_on(word: str):
    """SEARCH, except that a query with `word` in it is a provider outage."""
    def search(query: str, tags=(), agent: str = "") -> dict:
        if word in query.lower():
            raise Unavailable("http_503")
        return SEARCH(query, tags, agent)
    return search


class Spy:
    """Stands for ClaudeClient: an injected SDK is built as usual; building one WITHOUT an SDK (the real path) is counted and stopped."""
    built = 0

    def __new__(cls, budget, sdk=None):
        if sdk is not None:
            return ClaudeClient(budget, sdk)
        cls.built += 1
        raise RuntimeError("a real client was built")


@pytest.fixture
def env(tmp_path, monkeypatch):
    tune, held = tmp_path / "tune.jsonl", tmp_path / "held.jsonl"
    write_set(tune, [Q_ACCOUNT, Q_SWIFT, Q_FOOTBALL])
    write_set(held, [Q("a101", "basic", "how much does a swift payment cost"), Q("a102", "out_of_scope", "who won the football match")])
    for name, value in {"TUNE": tune, "HELDOUT": held, "from_file": lambda **_: FakeRouter(), "_counter": lambda: count_words,
                        "frozen_commit": lambda: "c" * 40, "provider_search": lambda router, count, cap, loop, on_served=None: SEARCH}.items():
        monkeypatch.setattr(eval_gate, name, value)
    monkeypatch.setattr(eval_gate, "ClaudeClient", Spy)
    from synapse.evals import regate
    monkeypatch.setattr(regate, "graded_client", lambda agent, budget: Spy(budget))
    Spy.built = 0
    return SimpleNamespaceEnv(tmp_path)


class SimpleNamespaceEnv:
    def __init__(self, tmp_path):
        self.tmp_path = tmp_path
        self.json = tmp_path / "out.json"


def run(env, *argv, replies=(), json_out=True):
    sdk = FakeSDK(list(replies))
    code = eval_gate.main([*argv, "--client", "fake", *(["--json", str(env.json)] if json_out else [])], sdk=sdk)
    return code, sdk


def test_cli_heldout_refuses_dirty_tree(env, monkeypatch, capsys):
    def dirty():
        raise RuntimeError("refusing to measure held-out: the working tree has uncommitted changes")
    monkeypatch.setattr(eval_gate, "frozen_commit", dirty)
    monkeypatch.setattr(eval_gate, "HELDOUT", env.tmp_path / "never-read.jsonl")
    monkeypatch.setattr(eval_gate, "from_file", lambda **_: pytest.fail("built the provider layer on a dirty tree"))
    assert eval_gate.main(["--set", "heldout", "--client", "fake"], sdk=FakeSDK([])) == 1
    assert "uncommitted" in capsys.readouterr().out


def test_cli_no_judge_and_sample_are_refused_for_heldout(env, monkeypatch):
    monkeypatch.setattr(eval_gate, "from_file", lambda **_: pytest.fail("ran after a refused flag"))
    assert run(env, "--set", "heldout", "--no-judge")[0] == 1
    assert run(env, "--set", "heldout", "--sample", "1")[0] == 1


def test_cli_no_judge_leaves_every_case_ungraded_and_exits_2(env, capsys):
    code, sdk = run(env, "--set", "tune", "--no-judge", replies=[text_reply("A SWIFT payment costs £15 [1]."), text_reply("A SWIFT payment costs £15 [1].")])
    out = capsys.readouterr().out
    assert len(sdk.calls) == 2 and code == 2
    assert "UNGRADED: 2 cases" in out


def test_cli_tune_run_writes_ids_and_masked_text_only(env, capsys):
    replies = [text_reply("A SWIFT payment costs £15 [1].")] * 2
    code, sdk = run(env, "--set", "tune", "--no-judge", replies=replies)
    out, written = capsys.readouterr().out, env.json.read_text()
    data = json.loads(written)
    assert code == 2 and re.fullmatch(r"[0-9a-f]{32}", data["run_id"]) and data["set"] == "tune" and data["cap"] == eval_gate.PASSAGE_TOKEN_CAP
    assert {c["run_id"] for c in data["cases"]} == {data["run_id"]} and all(re.fullmatch(r"[0-9a-f]{32}", c["answer_id"]) for c in data["cases"])
    assert [c["qid"] for c in data["cases"]] == ["a001", "a002", "a009"]
    assert set(data["metrics"]) >= set(THRESHOLDS) and data["tokens_used"] == 240
    assert "40118823" not in written + out and LEAK not in written and Q_SWIFT.question not in out and Q_FOOTBALL.question not in out


def test_cli_voice_channel_sends_below_floor_words_and_goodbyes_to_the_model(env, capsys):
    code, sdk = run(env, "--set", "tune", "--no-judge", "--channel", "voice", replies=[text_reply("A SWIFT payment costs £15 [1].")] * 8)
    data = json.loads(env.json.read_text())
    assert len(sdk.calls) == 8 and data["below_floor"]["goodbye_end_call"] == [0, 5] and data["below_floor"]["below_floor"] == [1, 3]
    assert "voice below the floor: below_floor 1/3" in capsys.readouterr().out


def test_cli_sample_takes_the_first_n_in_id_order(env):
    code, sdk = run(env, "--set", "tune", "--no-judge", "--sample", "2", replies=[text_reply("A SWIFT payment costs £15 [1].")])
    assert [c["qid"] for c in json.loads(env.json.read_text())["cases"]] == ["a001", "a002"] and len(sdk.calls) == 1


def test_cli_cap_flows_to_the_search(env, monkeypatch):
    seen = []
    monkeypatch.setattr(eval_gate, "provider_search", lambda router, count, cap, loop, on_served=None: seen.append(cap) or SEARCH)
    run(env, "--set", "tune", "--no-judge", "--cap", "96", replies=[text_reply("x [1].")] * 2)
    assert seen == [96]


def test_cli_heldout_reads_the_given_file_at_a_clean_commit(env, monkeypatch):
    monkeypatch.setattr(eval_gate, "provider_search", lambda router, count, cap, loop, on_served=None: FakeSearch({}))
    code, sdk = run(env, "--set", "heldout", json_out=False)
    assert code == 1 and sdk.calls == [] and not env.json.exists()


def test_cli_judge_outage_exits_2_and_says_ungraded(env, capsys):
    replies = [text_reply("A SWIFT payment costs £15 [1].")] * 2 + [api_error()] * 8
    code, sdk = run(env, "--set", "tune", replies=replies)
    assert code == 2 and "UNGRADED: 2 cases (judge or Claude unavailable); not a pass" in capsys.readouterr().out


def test_cli_a_real_client_is_built_only_without_the_fake_flag(env):
    assert eval_gate.main(["--set", "tune", "--client", "fake"]) == 2 and Spy.built == 0
    with pytest.raises(RuntimeError, match="real client"):
        eval_gate.main(["--set", "tune", "--no-judge"])
    assert Spy.built == 1


def test_estimate_reads_the_tuning_file_only_and_calls_nothing(env, monkeypatch, capsys):
    monkeypatch.setattr(eval_gate, "HELDOUT", env.tmp_path / "never-read.jsonl")
    monkeypatch.setattr(eval_gate, "from_file", lambda **_: pytest.fail("estimate built the provider layer"))
    assert eval_gate.main(["--estimate"]) == 0 and Spy.built == 0
    out = capsys.readouterr().out
    assert "3 questions" in out and "requests" in out and "tokens" in out and "basic 2" in out


def test_heldout_refuses_cap_and_json_before_reading_the_file(env, monkeypatch, capsys):
    monkeypatch.setattr(eval_gate, "HELDOUT", env.tmp_path / "never-read.jsonl")
    monkeypatch.setattr(eval_gate, "frozen_commit", lambda: pytest.fail("looked at the tree after a refused flag"))
    monkeypatch.setattr(eval_gate, "from_file", lambda **_: pytest.fail("ran after a refused flag"))
    assert run(env, "--set", "heldout", "--cap", "96", json_out=False)[0] == 1
    assert run(env, "--set", "heldout")[0] == 1 and not env.json.exists()
    assert "refused" in capsys.readouterr().out


def test_a_crash_exits_3_not_1(env, monkeypatch, capsys):
    monkeypatch.setattr(eval_gate, "from_file", lambda **_: (_ for _ in ()).throw(KeyError("status")))
    assert eval_gate.cli(["--set", "tune", "--client", "fake"], sdk=FakeSDK([])) == 3
    out = capsys.readouterr()
    assert "KeyError" in out.err + out.out and "status" not in out.err + out.out
    assert "3 the script crashed" in eval_gate.__doc__


NEVER_READ = "never-read.jsonl"


def refused_before_the_read(env, monkeypatch, capsys) -> str:
    """A held-out run that must stop in the preflight: the held-out path does not exist, so any read of it would raise."""
    monkeypatch.setattr(eval_gate, "HELDOUT", env.tmp_path / NEVER_READ)
    code, sdk = run(env, "--set", "heldout", json_out=False)
    out = capsys.readouterr().out
    assert code == 2 and sdk.calls == [] and "refused" in out and "gate:" not in out
    return out


def test_preflight_a_grounding_file_that_does_not_load_refuses_before_the_held_out_read(env, monkeypatch, capsys):
    def bad(**_):
        raise ConfigError("grounding.toml: providers.citetrail: an https URL needs client certificates (TLS_CLIENT_DIR), and this stack has none")
    monkeypatch.setattr(eval_gate, "from_file", bad)
    assert "TLS_CLIENT_DIR" in refused_before_the_read(env, monkeypatch, capsys)


def test_preflight_a_provider_whose_capabilities_did_not_load_refuses_before_the_held_out_read(env, monkeypatch, capsys):
    monkeypatch.setattr(eval_gate, "from_file", lambda **_: FakeRouter(["citetrail"]))
    assert "citetrail" in refused_before_the_read(env, monkeypatch, capsys)


FALLBACK_FILE = '[providers.citetrail]\nurl = "http://x:1"\nsecret_file = "/x"\ntimeout_s = 5.0\njudges = true\n[providers.citemind]\nurl = "http://x:2"\nsecret_file = "/x"\ntimeout_s = 2.0\n' \
    '[[route]]\nprimary = "citetrail"\nfallback = ["citemind"]\n'


@pytest.fixture
def with_fallback(env, monkeypatch):
    """A grounding file whose route has a fallback, and a record of how the gate built the router."""
    f = env.tmp_path / "grounding.toml"
    f.write_text(FALLBACK_FILE)
    monkeypatch.setenv("KNOWLEDGE_GROUNDING_FILE", str(f))
    built = []
    monkeypatch.setattr(eval_gate, "from_file", lambda **kw: built.append(kw) or FakeRouter(down=getattr(env, "down", ())))
    return built


def test_preflight_builds_no_fallback_unless_allowed_and_a_fallback_that_is_down_does_not_refuse(env, with_fallback, capsys):
    env.down = ["citemind"]
    loop = asyncio.new_event_loop()
    router = eval_gate.preflight(loop)
    assert router is not None and with_fallback[-1]["fallbacks"] is False
    assert isinstance(router.approved, ApprovedTexts)   # the gate's evidence is checked against the host's approved documents too
    assert eval_gate.preflight(loop, allow_fallback=True) is not None and with_fallback[-1]["fallbacks"] is True
    out = capsys.readouterr().out
    assert "refused" not in out and out.count("warning: fallback citemind is not usable") == 2   # FakeRouter reports it down both times


def test_preflight_reads_the_approved_text_from_the_folders_the_providers_are_seeded_from(env, with_fallback, monkeypatch):
    bank = env.tmp_path / "bank"
    bank.mkdir()
    (bank / "fees.md").write_text("---\naudience: public\napproved_by: gov-team\neffective_date: 2026-01-01\n---\n# Fees\n\nA SWIFT payment costs 15 pounds.\n", encoding="utf-8")
    monkeypatch.setenv("KNOWLEDGE_DOCS", str(bank))
    router = eval_gate.preflight(asyncio.new_event_loop())
    assert "SWIFT payment costs 15 pounds." in router.approved("fees").text and router.approved("nothing") is None


def test_preflight_a_primary_that_is_down_refuses_even_with_a_fallback_allowed(env, monkeypatch, with_fallback, capsys):
    env.down = ["citetrail"]
    code, sdk = run(env, "--set", "tune", "--allow-fallback", json_out=False)
    assert code == 2 and sdk.calls == [] and "citetrail" in capsys.readouterr().out


def test_heldout_refuses_allow_fallback_before_anything_is_built_or_read(env, monkeypatch, capsys):
    monkeypatch.setattr(eval_gate, "HELDOUT", env.tmp_path / NEVER_READ)
    monkeypatch.setattr(eval_gate, "from_file", lambda **_: pytest.fail("built the provider layer for a refused held-out run"))
    code, sdk = run(env, "--set", "heldout", "--allow-fallback", json_out=False)
    assert code == 1 and sdk.calls == [] and "--allow-fallback" in capsys.readouterr().out


def test_the_gate_line_prints_who_answered_for_every_set_even_with_no_json(env, monkeypatch, with_fallback, capsys):
    monkeypatch.setattr(eval_gate, "provider_search", answered_by("citetrail"))
    run(env, "--set", "tune", "--no-judge", json_out=False, replies=[text_reply("A SWIFT payment costs £15 [1].")] * 2)
    assert "answered by {'citetrail': 3}" in capsys.readouterr().out


def answered_by(name):
    def make(router, count, cap, loop, on_served=None):
        def search(query, tags=(), agent=""):
            on_served(name)
            return SEARCH(query, tags, agent)
        return search
    return make


def test_a_search_a_non_primary_provider_answered_aborts_the_run_before_any_question_is_answered(env, monkeypatch, with_fallback, capsys):
    monkeypatch.setattr(eval_gate, "provider_search", answered_by("citemind"))
    code, sdk = run(env, "--set", "tune")
    out = capsys.readouterr().out
    assert code == 2 and sdk.calls == [] and "fallback_answered" in out and "gate:" not in out and not env.json.exists()


def test_with_allow_fallback_the_run_goes_on_and_records_which_provider_answered_how_often(env, monkeypatch, with_fallback):
    monkeypatch.setattr(eval_gate, "provider_search", answered_by("citemind"))
    code, _ = run(env, "--set", "tune", "--no-judge", "--allow-fallback", replies=[text_reply("A SWIFT payment costs £15 [1].")] * 2)
    assert code == 2 and json.loads(env.json.read_text())["answered_by"] == {"citemind": 3}   # one search per question of the tuning set


def test_the_primary_and_the_cache_never_abort_and_are_recorded(env, monkeypatch, with_fallback):
    monkeypatch.setattr(eval_gate, "provider_search", answered_by("citetrail"))
    run(env, "--set", "tune", "--no-judge", replies=[text_reply("A SWIFT payment costs £15 [1].")] * 2)
    assert set(json.loads(env.json.read_text())["answered_by"]) == {"citetrail"}


def test_preflight_a_search_budget_that_would_clamp_the_provider_refuses_before_the_held_out_read(env, monkeypatch, capsys):
    monkeypatch.setenv("KNOWLEDGE_TIMEOUT_S", "2.5")   # the shipped citetrail timeout_s 5.0 would be cut to 2.2
    monkeypatch.setattr(eval_gate, "from_file", lambda **_: pytest.fail("probed the provider after the budget was refused"))
    assert "KNOWLEDGE_TIMEOUT_S" in refused_before_the_read(env, monkeypatch, capsys)


@pytest.mark.parametrize("timeout,set_s,ok", [(6.5, None, True), (9.0, 5.0, True), (3.0, 2.5, True), (3.0, 2.8, False),
                                              (3.0, None, False), (6.4, 5.0, True), (6.4, None, False)])
def test_the_budget_rule_six_and_a_half_or_every_provider_timeout_honoured_in_full(tmp_path, timeout, set_s, ok):
    """GRACE_S 0.1 and the reply's 0.2 s: KNOWLEDGE_TIMEOUT_S 3.0 honours a timeout_s up to 2.7."""
    from synapse.knowledge.ground.config import load_grounding
    f = tmp_path / "grounding.toml"
    f.write_text('[providers.citetrail]\nurl = "https://x:1"\nsecret_file = "/x"\njudges = true\n' + (f"timeout_s = {set_s}\n" if set_s else "")
                 + '\n[[route]]\nprimary = "citetrail"\n')
    why = eval_gate.budget_refusal(timeout, load_grounding(f))
    assert (why is None) == ok and (ok or "citetrail" in why)


def test_a_provider_outage_in_the_search_pass_stops_before_any_question_is_answered(env, monkeypatch, capsys):
    monkeypatch.setattr(eval_gate, "provider_search", lambda router, count, cap, loop, on_served=None: outage_on("football"))
    for split in ("tune", "heldout"):
        code, sdk = run(env, "--set", split, json_out=False)
        out = capsys.readouterr().out
        assert code == 2 and sdk.calls == [] and "search pass" in out and "gate:" not in out and "football" not in out


def test_a_provider_outage_after_the_search_pass_crashes_with_no_verdict_and_no_results_file(env, monkeypatch, capsys):
    monkeypatch.setattr(eval_gate, "provider_search", lambda router, count, cap, loop, on_served=None: outage_on("boom"))
    replies = [tool_reply("search_knowledge", {"query": "boom fee"})] + [text_reply("A SWIFT payment costs £15 [1].")] * 4
    code = eval_gate.cli(["--set", "tune", "--no-judge", "--client", "fake", "--json", str(env.json)], sdk=FakeSDK(replies))
    out = capsys.readouterr()
    assert code == 3 and "Unavailable" in out.err and "gate:" not in out.out and not env.json.exists()


def test_the_search_pass_answers_each_first_search_once_and_hands_other_queries_to_the_provider():
    live = FakeSearch({"swift": body(SWIFT)})
    search = eval_gate.search_pass([Q_SWIFT, Q_FOOTBALL], live)
    asked = list(live.queries)
    assert len(asked) == 2
    tags = AGENTS[agent_for(Q_SWIFT)]().tags
    from synapse.knowledge.answers import search_query
    assert search(search_query(Q_SWIFT.question), tags, agent_for(Q_SWIFT))["passages"] and live.queries == asked
    search("another query", tags, agent_for(Q_SWIFT))
    assert live.queries == [*asked, "another query"]


def test_the_case_record_and_the_run_question_go_through_mask_display():
    q = Q("a010", "basic", "my pin is four eight two one and tok_live_9f8e7d6c5b4a3210 and cust_48213 how much is a swift payment")
    r = answer_question(fake_client([text_reply("A SWIFT payment costs £15 [1].")]), q, SEARCH, TODAY)
    blob = json.dumps(answers.case_record(r, "r" * 32)) + r.question
    assert "four eight two one" not in blob and "48213" not in blob and "9f8e7d6c5b4a3210" not in blob
