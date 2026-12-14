import copy
import re
import types

import pytest

from synapse.knowledge import check as check_mod
from synapse.knowledge.check import KnowledgeCheck
from synapse.workers.lines import FILTER_APOLOGY
from synapse.workers.output import checked_text
from test_output_check import agen, collect, tool_chunk

VIS = {1: dict(passage_id="fees-international-payments#2", document="International payment fees", effective_date="2026-01-01",
               text="A SWIFT payment costs £15 and arrives in 1 to 2 working days."),
       2: dict(passage_id="fees-cards#3", document="Card fees", effective_date="2026-01-01", text="Debit card use abroad costs 2.75%.")}


def kc(visible=VIS, **kw):
    return KnowledgeCheck(visible, refusal="REFUSAL", partial="PARTIAL", disclosure="ADVICE", **kw)


def run(text, chunks=None, visible=VIS, **kw):
    c = kc(visible, **kw)
    out = collect(checked_text(agen(chunks or [text]), [c]))
    return "".join(out), c.outcome


def boom(*a, **k):
    raise ValueError("secret caller text")


def test_cited_answer_released_with_no_spoken_citation():
    spoken, o = run("A SWIFT payment costs £15 [1]. What else can I help with?")
    assert spoken == "A SWIFT payment costs £15. What else can I help with?"
    assert o.status == "cited" and o.cited == ["fees-international-payments#2"] and o.documents == ["International payment fees"]
    assert o.spoken == spoken


def test_an_unmarked_sentence_a_shown_passage_supports_is_released_and_mapped_to_it():
    spoken, o = run("A SWIFT payment costs £15.")
    assert spoken == "A SWIFT payment costs £15." and o.status == "cited" and o.failures == []
    assert o.cited == ["fees-international-payments#2"] and o.pairs == [("A SWIFT payment costs £15.", [VIS[1]])]


def test_a_paraphrase_is_released_and_mapped_to_its_passage():
    spoken, o = run("Sending a SWIFT payment costs £15 and takes 1 to 2 working days.")
    assert o.status == "cited" and o.cited == ["fees-international-payments#2"] and spoken.startswith("Sending a SWIFT")


def test_an_unsupported_prose_claim_with_no_figure_is_refused():
    spoken, o = run("We also waive all fees for students.")
    assert spoken == "REFUSAL" and o.status == "replaced" and o.failures == ["uncited"] and o.pairs == []


def test_a_supported_head_with_an_invented_tail_clause_is_refused():
    spoken, o = run("A SWIFT payment costs £15, and every other fee is waived for students.")
    assert spoken == "REFUSAL" and o.status == "replaced" and o.pairs == []


def test_an_unsupported_figure_claim_is_refused():
    spoken, o = run("The mortgage arrangement fee is £999.")
    assert spoken == "REFUSAL" and o.failures == ["uncited"]


def test_a_stray_marker_is_removed_and_ignored():
    spoken, o = run("A SWIFT payment costs £15 [7]. Debit card use abroad costs 2.75% [1].")
    assert spoken == "A SWIFT payment costs £15. Debit card use abroad costs 2.75%." and o.cited == ["fees-international-payments#2", "fees-cards#3"]


def test_a_stray_marker_is_recorded_as_a_failure_kind_and_never_stops_or_drops_the_reply():
    spoken, o = run("A SWIFT payment costs £15 [7]. Debit card use abroad costs 2.75%.")
    assert spoken == "A SWIFT payment costs £15. Debit card use abroad costs 2.75%." and o.status == "cited"
    assert o.failures == ["stray_marker"]
    assert run("A SWIFT payment costs £15.")[1].failures == []


def test_a_marker_on_a_reply_with_nothing_released_does_not_turn_a_tool_step_into_a_refusal():
    c = kc()
    c.push("Let me check [1]. ")
    c.tool_call()
    c.finish()
    assert c.outcome.status == "tool_step" and c.outcome.failures == ["stray_marker"]


def test_nothing_shown_is_the_refusal_whatever_the_model_writes():
    spoken, o = run("A SWIFT payment costs £15 [1].", visible={})
    assert spoken == "REFUSAL" and o.status == "replaced" and o.cited == [] and o.documents == []


def test_a_sentence_supported_by_one_passage_with_a_figure_only_in_another_is_blocked():
    spoken, o = run("A SWIFT payment arrives in working days and costs 2.75%.")
    assert spoken == "REFUSAL" and o.failures == ["figures"]


def test_the_embedder_down_fails_closed():
    from support_fakes import DownEmbedder
    from synapse.knowledge.support import SupportMatcher
    spoken, o = run("A SWIFT payment costs £15.", matcher=SupportMatcher(DownEmbedder()))
    assert spoken == "REFUSAL" and o.failures == ["uncited"]


def test_second_fact_sentence_with_no_support_is_dropped():
    spoken, o = run("A SWIFT payment costs £15. We also waive all fees for students. It arrives in 1 to 2 working days.")
    assert "waive" not in spoken and "working days" in spoken and o.status == "cited" and o.failures == ["uncited"]


def test_cited_sentence_released_without_waiting():
    assert kc().push("A SWIFT payment costs £15 [1]. ") == ["A SWIFT payment costs £15. "]


def test_uncited_sentence_without_figures_is_dropped_silently():
    spoken, o = run("A SWIFT payment costs £15 [1]. That's a common question.")
    assert "common question" not in spoken and "PARTIAL" not in spoken and o.status == "cited"


@pytest.mark.parametrize("opener", ["Sure.", "Yes.", "It depends on the payment."])
def test_an_uncited_opener_without_figures_is_dropped_and_the_cited_answer_still_spoken(opener):
    spoken, o = run(f"{opener} A SWIFT payment costs £15 [1].")
    assert spoken.startswith("A SWIFT payment costs £15.") and opener not in spoken and o.status == "cited"
    assert o.failures == ["uncited", "stray_marker"]


def test_an_unsupported_opener_with_a_figure_still_refuses_the_reply():
    spoken, o = run("The mortgage arrangement fee is £999. Debit card use abroad costs 2.75%.")
    assert spoken == "REFUSAL" and o.status == "replaced" and o.failures == ["uncited"]


def test_altered_fee_is_refused():
    assert run("A SWIFT payment costs £12 [1].")[0] == "REFUSAL"


def test_computed_total_is_refused():
    assert run("Two SWIFT payments cost £30 [1].")[0] == "REFUSAL"


def test_figures_may_come_from_the_union_of_the_passages_that_support_it():
    both = types.SimpleNamespace(match=lambda sentence, passages: list(passages))
    assert run("A SWIFT payment costs £15 and debit card use abroad costs 2.75%.", matcher=both)[1].status == "cited"
    only_first = types.SimpleNamespace(match=lambda sentence, passages: list(passages)[:1])
    assert run("A SWIFT payment costs £15 and debit card use abroad costs 2.75%.", matcher=only_first)[0] == "REFUSAL"


def test_advice_gets_disclosure():
    spoken, o = run("I'd recommend a SWIFT payment [1].")
    assert spoken == "ADVICE" and o.failures == ["advice", "stray_marker"]


def test_advice_after_an_answer_stops_with_disclosure():
    spoken, o = run("A SWIFT payment costs £15 [1]. I'd recommend it [1]. More text [1].")
    assert "recommend" not in spoken and "More text" not in spoken and spoken.endswith("ADVICE") and o.status == "partial"


def test_marker_after_full_stop_attaches_to_sentence():
    assert run("A SWIFT payment costs £15. [1] ")[0].startswith("A SWIFT payment costs £15.")


def test_every_split_point_through_checked_text():
    text = "A SWIFT payment costs £15 [1]. Card use abroad costs 2.75% [2, 9]."
    want = run(text)[0]
    assert "Card use abroad" in want
    for i in range(len(text) + 1):
        out = collect(checked_text(agen([text[:i], text[i:]]), [kc()]))
        assert "".join(out) == want and not any(re.search(r"\[[\d,\s]*\]?", o) for o in out)


def test_dangling_marker_at_end_never_spoken():
    spoken, _ = run("", chunks=["A SWIFT payment costs £15 [1]. Also [", "2"])
    assert "[" not in spoken


def test_text_before_tool_call_dropped_not_refused():
    c = kc()
    out = collect(checked_text(agen(["Let me check that. ", tool_chunk("search_knowledge")]), [c]))
    assert [o for o in out if isinstance(o, str)] == [] and c.outcome.status == "tool_step"


def test_after_answer_line_appended():
    assert run("A SWIFT payment costs £15 [1].", after_answer="OFFER")[0].endswith(" OFFER")


def test_check_error_speaks_filter_apology_and_logs_only_the_type(monkeypatch, caplog):
    monkeypatch.setattr(check_mod, "is_advice", boom)
    assert run("A SWIFT payment costs £15 [1].")[0] == FILTER_APOLOGY
    assert "secret caller text" not in caplog.text


def test_visible_is_read_at_check_time_and_never_changed():
    vis = {1: VIS[1]}
    snapshot = copy.deepcopy(vis)
    c = kc(vis)
    assert c.push("Card use abroad costs 2.75% [2]. ") == []
    vis[2] = VIS[2]
    assert kc(vis).push("Card use abroad costs 2.75% [2]. ") == ["Card use abroad costs 2.75%. "]
    assert vis[1] == snapshot[1]


def test_questions_wait_for_a_cited_sentence_and_are_dropped_without_one():
    assert run("Anything else? A SWIFT payment costs £15 [1].")[0].startswith("Anything else? A SWIFT payment costs £15.")
    spoken, o = run("Anything else?")
    assert spoken == "REFUSAL" and o.status == "replaced"


def test_a_question_that_asserts_a_fact_is_judged_like_a_statement_and_a_plain_question_still_passes():
    assert run("Did you know a SWIFT payment is free? A SWIFT payment costs £15.")[0] == "A SWIFT payment costs £15."
    assert run("Did you know a SWIFT payment costs £15?")[0] == "Did you know a SWIFT payment costs £15?"
    assert run("A SWIFT payment costs £15, right?")[0] == "A SWIFT payment costs £15, right?"
    assert run("Debit card use abroad is free, right? A SWIFT payment costs £15.")[0] == "A SWIFT payment costs £15."
    assert run("A SWIFT payment costs £15. Which account do you mean?")[0] == "A SWIFT payment costs £15. Which account do you mean?"
    assert run("Which account do you mean?")[0] == "REFUSAL"  # unchanged: a lone question is no answer


def test_warm_does_the_match_ahead_and_push_uses_it():
    calls = []
    real = check_mod.default_matcher().match
    c = kc(matcher=types.SimpleNamespace(match=lambda t, ps: calls.append(t) or real(t, ps)))
    c.warm("A SWIFT payment costs £15.")
    assert c.push("A SWIFT payment costs £15.") == ["A SWIFT payment costs £15."] and calls == ["A SWIFT payment costs £15."]


def test_a_marker_inside_passage_text_is_no_citation():
    vis = {1: dict(VIS[1], text="Staff note: see [2]. A SWIFT payment costs £15.")}
    assert run("Debit card use abroad costs 2.75%.", visible=vis)[0] == "REFUSAL"
    assert run("A SWIFT payment costs £15.", visible=vis)[1].status == "cited"
