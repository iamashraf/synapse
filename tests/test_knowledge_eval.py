"""Retrieval measurement. Nothing here computes held-out results; tests/heldout_recompute.py does, only when run by name."""
import json
import re

import pytest

from scripts import eval_retrieval
from scripts.eval_retrieval import (THRESHOLDS, all_gate_scores, choose_method, compare, evaluate, frozen_commit, gate_metrics, is_relevant,
                                    load_questions, retrieval_metrics, tune_gate, wilson)
from synapse.knowledge import search
from synapse.knowledge.embed import BgeEmbedder, model_dir
from synapse.knowledge.index import Index
from synapse.knowledge.passages import Passage, load_corpus
from knowledge_fakes import count_words, drop_floor_for_fake_scores, write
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
    drop_floor_for_fake_scores(monkeypatch)
    monkeypatch.setattr(search, "GATE_THRESHOLD", 1e-9)
    qs = [{**q("a", docs=["fees-a"], must=["£20"]), "question": "SWIFT sending costs"},
          {**q("b", docs=["cards-c"], must=["freeze"]), "question": "lost card"},
          {**q("c", kind="out_of_scope"), "question": "cinema listings"}]
    report = evaluate(index, qs)
    assert report["by_kind"]["basic"]["n"] == 2 and report["by_kind"]["out_of_scope"]["refused"] == 1.0
    assert report["by_kind"]["basic"]["misses_at_3"] == report["by_kind"]["basic"]["misses_answered_by_other_doc"] == []
    qs[0]["docs"] = ["cards-c"]   # now the label text sits only in other documents' passages
    qs[0]["must_contain"] = ["£20"]
    report = evaluate(index, qs)
    assert report["by_kind"]["basic"]["misses_answered_by_other_doc"] == ["a"]
    assert report["p50_search_ms"] >= 0


def test_evaluate_reports_counts(tmp_path, monkeypatch):
    write(tmp_path, "fees-a", "public", "# Fees A\n## Abroad\nA SWIFT payment costs £20.")
    write(tmp_path, "cards-c", "public", "# Cards\n## Lost\nFreeze a lost card in the app.")
    monkeypatch.setattr(search, "METHOD", "keyword")
    monkeypatch.setattr(search, "GATE_SIGNAL", "bm25_top")
    drop_floor_for_fake_scores(monkeypatch)
    monkeypatch.setattr(search, "GATE_THRESHOLD", 1e-9)
    qs = [{**q("a", docs=["fees-a"], must=["£20"]), "question": "SWIFT costs"},
          {**q("b", docs=["cards-c"], must=["freeze"]), "question": "weather"},
          {**q("c", kind="near_miss"), "question": "lost card insurance"},
          {**q("d", kind="out_of_scope"), "question": "cinema listings"}]
    report = evaluate(Index.build(load_corpus(tmp_path, count_words)), qs)
    assert report["counts"] == {"recall_at_3": [1, 2], "false_refusal": [1, 2], "false_answer_near_miss": [1, 1],
                                "false_answer_out_of_scope": [0, 1], "false_answer": [1, 2]}


def test_wilson_interval():
    lo, hi = wilson(34, 38)
    assert (round(lo, 3), round(hi, 3)) == (0.759, 0.958)
    assert wilson(0, 10)[0] == 0 and wilson(10, 10)[1] == pytest.approx(1)


def _git_repo(path):
    import subprocess
    def git(*args):
        subprocess.run(["git", *args], cwd=path, check=True, capture_output=True, timeout=30)
    git("init", "-q")
    (path / "f.txt").write_text("x")
    git("add", "f.txt")
    git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "c")
    return path


def test_frozen_commit_records_head_of_a_clean_tree(tmp_path):
    repo = _git_repo(tmp_path)
    assert re.fullmatch(r"[0-9a-f]{40}", frozen_commit(repo))


@pytest.mark.parametrize("change", ["modified", "untracked"])
def test_frozen_commit_refuses_a_dirty_tree(tmp_path, change):
    repo = _git_repo(tmp_path)
    (repo / ("f.txt" if change == "modified" else "new.txt")).write_text("changed")
    with pytest.raises(RuntimeError, match="uncommitted"):
        frozen_commit(repo)


def test_heldout_cli_refuses_a_dirty_tree_before_building(monkeypatch, capsys):
    def dirty(cwd=None):
        raise RuntimeError("uncommitted changes")
    monkeypatch.setattr(eval_retrieval, "frozen_commit", dirty)
    monkeypatch.setattr(eval_retrieval, "_build", lambda: pytest.fail("built the index on a dirty tree"))
    assert eval_retrieval.main(["--split", "heldout"]) == 2
    assert "uncommitted" in capsys.readouterr().out


def test_tuning_functions_refuse_heldout_rows():
    with pytest.raises(ValueError):
        tune_gate({"cosine_top": {"a": .5}}, [q("a", split="heldout")], "fused")
    with pytest.raises(ValueError):
        choose_method({"keyword": {"recall_at_3": 1, "mrr": 1, "splits": ["tuning", "heldout"]}})


def test_thresholds_are_the_plan_values():
    assert THRESHOLDS == {"recall_at_3": 0.85, "mrr": 0.70, "false_refusal": 0.10, "false_answer_out_of_scope": 0.10,
                          "false_answer_near_miss": 0.50}


@pytest.mark.needs_models
@pytest.mark.slow  # loads the embedding model and embeds the answer set
def test_labels_resolve_with_model_tokens(real_index):
    ps = real_index._passages
    for x in load_questions():
        if x["docs"]:
            assert any(is_relevant(p, x) for p in ps), x["id"]


@pytest.mark.needs_models
def test_settings_come_from_the_tuning_split(real_index):
    t = [x for x in load_questions() if x["split"] == "tuning"]
    assert choose_method(compare(real_index, t)) == (search.METHOD, search.QUERY_INSTRUCTION_ON)   # compare(): the 5-variant measurement, also used by the CLI
    signal, threshold = tune_gate(all_gate_scores(real_index, t), t, search.METHOD)
    assert (signal, threshold) == (search.GATE_SIGNAL, pytest.approx(search.GATE_THRESHOLD))


@pytest.mark.needs_models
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


# The held-out numbers recorded in knowledge/eval/results.json were computed by the CLI at frozen commit 6a7bdf9
# (the decision record says how the read happened). The default run checks the recorded values only and never
# touches held-out rows; recomputing them is tests/heldout_recompute.py, run only when named explicitly.
# The two missed targets stay strict expected failures so the miss is reported on every run.
RESULTS = json.loads((DOCS.parent / "eval" / "results.json").read_text(encoding="utf-8"))
MISSED = {
    "false_answer_out_of_scope": "held-out miss at 6a7bdf9: out-of-scope not refused 0.200 (2 of 10) > ceiling 0.10",
    "false_answer_near_miss": "held-out miss at 6a7bdf9: near-miss not refused 0.786 (11 of 14) > ceiling 0.50",
}


@pytest.mark.parametrize("name,limit", [
    ("recall_at_3", .85), ("mrr", .70), ("false_refusal", .10),
    pytest.param("false_answer_out_of_scope", .10, marks=pytest.mark.xfail(strict=True, reason=MISSED["false_answer_out_of_scope"])),
    pytest.param("false_answer_near_miss", .50, marks=pytest.mark.xfail(strict=True, reason=MISSED["false_answer_near_miss"])),
])
def test_heldout_meets_thresholds(name, limit):
    """The recorded held-out values against the targets."""
    assert THRESHOLDS[name] == limit
    value = RESULTS["heldout"][name]
    assert (value >= limit) if name in ("recall_at_3", "mrr") else (value <= limit), f"{name}={value:.3f}"


def test_recorded_constants_are_the_shipped_constants():
    assert RESULTS["constants"] == {"METHOD": search.METHOD, "QUERY_INSTRUCTION_ON": search.QUERY_INSTRUCTION_ON,
                                    "GATE_SIGNAL": search.GATE_SIGNAL, "GATE_THRESHOLD": search.GATE_THRESHOLD}
    assert RESULTS["constants"] == RESULTS["tuning"]["recommended"]
    assert RESULTS["commit"] == "6a7bdf98f25131638fb4370974be2f054e758e5d"


@pytest.mark.parametrize("part", ["tuning_gate", "heldout"])
def test_recorded_counts_match_the_rates(part):
    counts = RESULTS["counts"][part]
    rates = RESULTS["heldout"] if part == "heldout" else RESULTS["tuning"]["gate_by_signal"][RESULTS["constants"]["GATE_SIGNAL"]]
    for name, (k, n) in counts.items():
        assert 0 <= k <= n and rates[name] == pytest.approx(k / n, abs=1e-9), name
    assert counts["false_refusal"][1] == 38 and counts["false_answer_near_miss"][1] == 14 and counts["false_answer_out_of_scope"][1] == 10


def test_recorded_heldout_counts_add_up():
    h = RESULTS["heldout"]
    kinds = h["by_kind"]
    assert sum(k["n"] for k in kinds.values()) == h["n"] == 62
    assert sum(kinds[k]["n"] for k in ("basic", "constrained", "conflicting")) == RESULTS["counts"]["heldout"]["recall_at_3"][1]
    recalled = sum(round(kinds[k]["recall_at_3"] * kinds[k]["n"]) for k in ("basic", "constrained", "conflicting"))
    assert recalled == RESULTS["counts"]["heldout"]["recall_at_3"][0]
    assert round((1 - kinds["near_miss"]["refused"]) * 14) == RESULTS["counts"]["heldout"]["false_answer_near_miss"][0]
    assert round((1 - kinds["out_of_scope"]["refused"]) * 10) == RESULTS["counts"]["heldout"]["false_answer_out_of_scope"][0]


@pytest.mark.needs_models
def test_search_refuses_with_no_passages(real_index):
    r = search.search(real_index, "what film is showing at the cinema tonight", "unverified")
    assert r.status == "not_in_context" and r.passages == []


@pytest.mark.needs_models
def test_nothing_searchable_is_refused(real_index):
    for text in ("?!", "what is the", "💳"):
        r = search.search(real_index, text, "verified")
        assert r.status == "not_in_context" and r.passages == [], text


@pytest.mark.needs_models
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
