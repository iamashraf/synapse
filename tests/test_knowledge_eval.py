"""Retrieval measurement. The held-out tests read the held-out split; the plan runs them only after tuning is frozen."""
import pytest

from scripts.eval_retrieval import (THRESHOLDS, all_gate_scores, choose_method, compare, evaluate, gate_metrics, is_relevant,
                                    load_questions, retrieval_metrics, tune_gate)
from synapse.knowledge import search
from synapse.knowledge.embed import BgeEmbedder, model_dir
from synapse.knowledge.index import Index
from synapse.knowledge.passages import Passage, load_corpus
from knowledge_fakes import count_words, write
from test_knowledge_corpus import DOCS


def P(doc_id: str, text: str = "x") -> Passage:
    return Passage(f"{doc_id}#0", doc_id, doc_id, doc_id, "public", text)


def q(qid: str, docs=(), kind="basic", split="tuning", must=("x",)) -> dict:
    unanswerable = kind in {"near_miss", "out_of_scope"}
    return {"id": qid, "split": split, "kind": kind, "question": qid, "docs": [] if unanswerable else list(docs) or ["d1"],
            "must_contain": [] if unanswerable else list(must)}


@pytest.fixture(scope="module")
def bge():
    d = model_dir()
    if not (d / "model.onnx").is_file() or not (d / "tokenizer.json").is_file():
        raise FileNotFoundError(f"bge-small model files missing in {d}; run scripts/fetch_models.py")
    return BgeEmbedder(d)


@pytest.fixture(scope="module")
def real_index(bge):
    return Index.build(load_corpus(DOCS, bge.count_tokens), bge)


def test_metrics_on_a_known_ranking():
    qs = [q("a", docs=["d1"]), q("b", docs=["d2"])]
    r = {"a": [P("d9"), P("d1")], "b": [P("d8"), P("d7"), P("d6"), P("d2")]}
    m = retrieval_metrics(r, qs)
    assert m["recall_at_3"] == 0.5 and m["mrr"] == pytest.approx((1 / 2 + 1 / 4) / 2)


def test_relevance_needs_the_label_text():
    assert is_relevant(P("d1", "Fee is £20"), q("a", docs=["d1"], must=["£20"]))
    assert not is_relevant(P("d1", "Fee is £25"), q("a", docs=["d1"], must=["£20"]))
    assert not is_relevant(P("d2", "Fee is £20"), q("a", docs=["d1"], must=["£20"]))


def test_recall_needs_every_expected_document():
    qs = [q("a", docs=["d1", "d2"])]
    assert retrieval_metrics({"a": [P("d1"), P("d3"), P("d4"), P("d2")]}, qs)["recall_at_3"] == 0
    assert retrieval_metrics({"a": [P("d1"), P("d2")]}, qs)["recall_at_3"] == 1


def test_gate_metrics():
    qs = [q("a", kind="basic"), q("b", kind="near_miss"), q("c", kind="out_of_scope")]
    g = gate_metrics({"a": 0.9, "b": 0.7, "c": 0.2}, qs, threshold=0.5)
    assert g["false_refusal"] == 0 and g["false_answer_near_miss"] == 1 and g["false_answer_out_of_scope"] == 0
    assert g["false_answer"] == 0.5


def test_tune_gate_separates_and_prefers_lower():
    qs = [q("a", kind="basic"), q("b", kind="out_of_scope")]
    assert tune_gate({"cosine_top": {"a": .8, "b": .4}, "bm25_top": {"a": 1, "b": 1}}, qs, "fused") == ("cosine_top", pytest.approx(.6))


def test_tune_gate_keeps_false_refusal_under_the_ceiling():
    # the plan's equal-weight cost would pick .8 (refuses a: FR 1/2, FA 0, cost .5);
    # the owner's rule only considers thresholds with FR <= 0.10, so .35 wins although c and d get through
    qs = [q("a", kind="basic"), q("b", kind="basic"), q("c", kind="out_of_scope"), q("d", kind="near_miss"), q("e", kind="out_of_scope")]
    assert tune_gate({"cosine_top": {"a": .5, "b": .9, "c": .6, "d": .7, "e": .2}}, qs, "fused") == ("cosine_top", pytest.approx(.35))


def test_tune_gate_with_no_threshold_under_the_ceiling_raises():
    qs = [q("a", kind="basic"), q("b", kind="basic"), q("c", kind="out_of_scope")]
    with pytest.raises(ValueError):
        tune_gate({"cosine_top": {"a": .1, "b": .2, "c": .9}}, qs, "fused")   # the lowest cut already refuses a


def test_tune_gate_picks_lowest_false_answer_within_the_ceiling():
    ans = [q(f"a{i}", kind="basic") for i in range(10)]
    qs = [*ans, q("c", kind="out_of_scope"), q("d", kind="near_miss")]
    scores = {"c": .2, "d": .5, "a0": .4, **{f"a{i}": .8 for i in range(1, 10)}}
    # .3 lets d through (FA 1/2); .45 refuses a0 (FR .1, allowed) and lets d through; .65 refuses c, d and a0: FA 0, FR .1
    assert tune_gate({"cosine_top": scores}, qs, "fused") == ("cosine_top", pytest.approx(.65))


def test_tune_gate_ties_go_to_the_lower_threshold_and_method_signal():
    ans = [q(f"a{i}", kind="basic") for i in range(10)]
    qs10 = [*ans, q("c", kind="out_of_scope")]
    scores = {"c": .2, "a0": .4, **{f"a{i}": .8 for i in range(1, 10)}}
    # .3 (FR 0) and .6 (FR .1) both let nothing through, so the lower one wins
    assert tune_gate({"cosine_top": scores}, qs10, "fused") == ("cosine_top", pytest.approx(.3))
    qs = [q("a", kind="basic"), q("b", kind="basic"), q("c", kind="out_of_scope")]
    same = {"a": 2.0, "b": 3.0, "c": 1.0}
    assert tune_gate({"cosine_top": same, "bm25_top": same}, qs, "keyword")[0] == "bm25_top"
    assert tune_gate({"cosine_top": same, "bm25_top": same}, qs, "vector")[0] == "cosine_top"


def test_choose_method_prefers_simpler_unless_clearly_better():
    def m(recall, mrr):
        return {"recall_at_3": recall, "mrr": mrr, "splits": ["tuning"]}
    base = {"keyword": m(.80, .70), "vector": m(.81, .70), "vector_noinstruct": m(.70, .60), "fused": m(.81, .71), "fused_noinstruct": m(.5, .5)}
    assert choose_method(base) == ("keyword", True)
    assert choose_method({**base, "fused_noinstruct": m(.83, .70)}) == ("fused", False)
    assert choose_method({**base, "vector": m(.80, .73)}) == ("vector", True)          # recall tie, MRR +0.03
    assert choose_method({**base, "vector": m(.82, .80), "fused": m(.83, .80)}) == ("vector", True)


def test_evaluate_breaks_down_by_kind_and_flags_facts_in_other_documents(tmp_path, monkeypatch):
    write(tmp_path, "fees-a", "public", "# Fees A\n## Abroad\nA SWIFT payment costs £20.")
    write(tmp_path, "guide-b", "public", "# Guide B\n## Abroad\nSending by SWIFT costs £20 as well.")
    write(tmp_path, "cards-c", "public", "# Cards\n## Lost\nFreeze a lost card in the app.")
    index = Index.build(load_corpus(tmp_path, count_words))
    monkeypatch.setattr(search, "METHOD", "keyword")
    monkeypatch.setattr(search, "GATE_SIGNAL", "bm25_top")
    monkeypatch.setattr(search, "GATE_THRESHOLD", 1e-9)
    qs = [{**q("a", docs=["fees-a"], must=["£20"]), "question": "SWIFT sending costs"},
          {**q("b", docs=["cards-c"], must=["freeze"]), "question": "lost card"},
          {**q("c", kind="out_of_scope"), "question": "football results"}]
    report = evaluate(index, qs)
    assert report["by_kind"]["basic"]["n"] == 2 and report["by_kind"]["out_of_scope"]["refused"] == 1.0
    assert report["by_kind"]["basic"]["misses_at_3"] == report["by_kind"]["basic"]["misses_answered_by_other_doc"] == []
    qs[0]["docs"] = ["cards-c"]   # now the label text sits only in other documents' passages
    qs[0]["must_contain"] = ["£20"]
    report = evaluate(index, qs)
    assert report["by_kind"]["basic"]["misses_answered_by_other_doc"] == ["a"]
    assert report["p50_search_ms"] >= 0


def test_tuning_functions_refuse_heldout_rows():
    with pytest.raises(ValueError):
        tune_gate({"cosine_top": {"a": .5}}, [q("a", split="heldout")], "fused")
    with pytest.raises(ValueError):
        choose_method({"keyword": {"recall_at_3": 1, "mrr": 1, "splits": ["tuning", "heldout"]}})


def test_thresholds_are_the_plan_values():
    assert THRESHOLDS == {"recall_at_3": 0.85, "mrr": 0.70, "false_refusal": 0.10, "false_answer_out_of_scope": 0.10,
                          "false_answer_near_miss": 0.50}


def test_labels_resolve_with_model_tokens(real_index):
    ps = real_index._passages
    for x in load_questions():
        if x["docs"]:
            assert any(is_relevant(p, x) for p in ps), x["id"]


def test_settings_come_from_the_tuning_split(real_index):
    t = [x for x in load_questions() if x["split"] == "tuning"]
    assert choose_method(compare(real_index, t)) == (search.METHOD, search.QUERY_INSTRUCTION_ON)   # compare(): the 5-variant measurement, also used by the CLI
    signal, threshold = tune_gate(all_gate_scores(real_index, t), t, search.METHOD)
    assert (signal, threshold) == (search.GATE_SIGNAL, pytest.approx(search.GATE_THRESHOLD))


def test_shipped_gate_is_lowest_false_answer_within_the_ceiling(real_index):
    t = [x for x in load_questions() if x["split"] == "tuning"]
    scores = all_gate_scores(real_index, t)[search.GATE_SIGNAL]
    chosen = gate_metrics(scores, t, search.GATE_THRESHOLD)
    assert chosen["false_refusal"] <= THRESHOLDS["false_refusal"]
    values = sorted(set(scores.values()))
    for threshold in ((a + b) / 2 for a, b in zip(values, values[1:])):
        g = gate_metrics(scores, t, threshold)
        if g["false_refusal"] <= THRESHOLDS["false_refusal"]:
            assert g["false_answer"] >= chosen["false_answer"], threshold


@pytest.fixture(scope="module")
def heldout_report(real_index):
    return evaluate(real_index, [x for x in load_questions() if x["split"] == "heldout"])


# Held-out was read once, at frozen commit 6a7bdf9 (knowledge/eval/results.json). Two gate targets were missed;
# they stay strict expected failures so the miss is reported on every run and a change that meets them is noticed.
MISSED = {
    "false_answer_out_of_scope": "held-out miss at 6a7bdf9: out-of-scope not refused 0.200 > ceiling 0.10",
    "false_answer_near_miss": "held-out miss at 6a7bdf9: near-miss not refused 0.786 > ceiling 0.50",
}


@pytest.mark.parametrize("name,limit", [
    ("recall_at_3", .85), ("mrr", .70), ("false_refusal", .10),
    pytest.param("false_answer_out_of_scope", .10, marks=pytest.mark.xfail(strict=True, reason=MISSED["false_answer_out_of_scope"])),
    pytest.param("false_answer_near_miss", .50, marks=pytest.mark.xfail(strict=True, reason=MISSED["false_answer_near_miss"])),
])
def test_heldout_meets_thresholds(heldout_report, name, limit):
    assert THRESHOLDS[name] == limit
    if name in ("recall_at_3", "mrr"):
        assert heldout_report[name] >= limit, heldout_report
    else:
        assert heldout_report[name] <= limit, heldout_report


def test_search_refuses_with_no_passages(real_index):
    r = search.search(real_index, "who won the football last night", "unverified")
    assert r.status == "not_in_context" and r.passages == []


def test_nothing_searchable_is_refused(real_index):
    for text in ("?!", "what is the", "💳"):
        r = search.search(real_index, text, "verified")
        assert r.status == "not_in_context" and r.passages == [], text


def test_search_returns_at_most_top_k(real_index):
    r = search.search(real_index, "how much does a SWIFT payment cost", "unverified")
    assert r.status == "ok" and 1 <= len(r.passages) <= search.TOP_K
    assert all(p.audience == "public" for p, _ in r.passages)


def test_needs_embedder(monkeypatch):
    monkeypatch.setattr(search, "METHOD", "keyword")
    monkeypatch.setattr(search, "GATE_SIGNAL", "bm25_top")
    assert not search.needs_embedder()
    monkeypatch.setattr(search, "GATE_SIGNAL", "cosine_top")
    assert search.needs_embedder()
    monkeypatch.setattr(search, "GATE_SIGNAL", "bm25_top")
    monkeypatch.setattr(search, "METHOD", "fused")
    assert search.needs_embedder()
