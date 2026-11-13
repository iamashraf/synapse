"""Measure retrieval on the knowledge question set. Deterministic: no model call except the local embedder.

  --split tuning   compare 5 retrieval variants, tune the refusal gate, print the recommended search.py constants
  --split heldout  score the constants in search.py; exit 1 if any metric misses THRESHOLDS

Weak relevance labels and the metrics follow policy-rag's run_eval.py (ideas only; no code copied).
"""
import argparse
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # run as a script
from synapse.knowledge import search  # noqa: E402
from synapse.knowledge.index import Index  # noqa: E402
from synapse.knowledge.passages import Passage, load_corpus  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
QUESTIONS = ROOT / "knowledge" / "eval" / "questions.jsonl"
DOCS = ROOT / "knowledge" / "docs"
TIER = "verified"   # so questions on the two verified-only documents are answerable; the tier filter is tested elsewhere
UNANSWERABLE = {"near_miss", "out_of_scope"}
KINDS = ("basic", "constrained", "conflicting", "near_miss", "out_of_scope")
THRESHOLDS = {"recall_at_3": 0.85, "mrr": 0.70, "false_refusal": 0.10, "false_answer_out_of_scope": 0.10, "false_answer_near_miss": 0.50}
FLOORS = {"recall_at_3", "mrr"}
# variant name -> (method, query instruction on); simpler methods first
VARIANTS = {"keyword": ("keyword", True), "vector": ("vector", True), "vector_noinstruct": ("vector", False),
            "fused": ("fused", True), "fused_noinstruct": ("fused", False)}
COMPLEXITY = ("keyword", "vector", "fused")
MARGIN = 0.02
EPS = 1e-9


def load_questions(path: Path = QUESTIONS) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def is_relevant(p: Passage, q: dict) -> bool:
    return p.doc_id in q["docs"] and all(s.lower() in p.text.lower() for s in q["must_contain"])


def _answerable(qs: list[dict]) -> list[dict]:
    return [q for q in qs if q["kind"] not in UNANSWERABLE]


def _rate(flags: list[bool]) -> float:
    return sum(flags) / len(flags) if flags else 0.0


def retrieval_metrics(rankings: dict[str, list[Passage]], qs: list[dict]) -> dict:
    recall, rr = [], []
    for q in _answerable(qs):
        ranked = rankings.get(q["id"], [])
        recall.append(all(any(p.doc_id == d and is_relevant(p, q) for p in ranked[:3]) for d in q["docs"]))
        rr.append(next((1 / i for i, p in enumerate(ranked[:10], 1) if is_relevant(p, q)), 0.0))
    return {"recall_at_3": _rate(recall), "mrr": sum(rr) / len(rr) if rr else 0.0}


def gate_metrics(scores: dict[str, float], qs: list[dict], threshold: float) -> dict:
    answered = {q["id"]: scores[q["id"]] >= threshold for q in qs}
    return {
        "false_refusal": _rate([not answered[q["id"]] for q in _answerable(qs)]),
        "false_answer_near_miss": _rate([answered[q["id"]] for q in qs if q["kind"] == "near_miss"]),
        "false_answer_out_of_scope": _rate([answered[q["id"]] for q in qs if q["kind"] == "out_of_scope"]),
        "false_answer": _rate([answered[q["id"]] for q in qs if q["kind"] in UNANSWERABLE]),
    }


def _tuning_only(qs: list[dict]) -> None:
    if any(q["split"] != "tuning" for q in qs):
        raise ValueError("tuning functions accept tuning-split questions only")


def _rank(index: Index, method: str, instruct: bool, query: str, n: int = 10) -> list[Passage]:
    if method == "keyword":
        hits = index.keyword(query, TIER, n)
    elif method == "vector":
        hits = index.vector(query, TIER, n, instruct=instruct)
    else:
        hits = index.fused(query, TIER, n, instruct=instruct)
    return [p for p, _ in hits[:n]]


def compare(index: Index, qs: list[dict]) -> dict[str, dict]:
    """The 5-variant measurement. Each result records the splits it was measured on."""
    splits = sorted({q["split"] for q in qs})
    out = {}
    for name, (method, instruct) in VARIANTS.items():
        rankings = {q["id"]: _rank(index, method, instruct, q["question"]) for q in _answerable(qs)}
        out[name] = {**retrieval_metrics(rankings, qs), "splits": splits}
    return out


def _better(a: dict, b: dict) -> bool:
    return (a["recall_at_3"], a["mrr"]) > (b["recall_at_3"], b["mrr"])


def choose_method(results: dict[str, dict]) -> tuple[str, bool]:
    if any(r.get("splits") != ["tuning"] for r in results.values()):
        raise ValueError("choose_method accepts results measured on the tuning split only")
    best: dict[str, tuple[bool, dict]] = {}
    for name, r in results.items():   # the better instruction setting per method; a tie keeps the first listed (on)
        method, instruct = VARIANTS[name]
        if method not in best or _better(r, best[method][1]):
            best[method] = (instruct, r)
    chosen = COMPLEXITY[0]
    for method in COMPLEXITY[1:]:
        if method not in best:
            continue
        new, cur = best[method][1], best[chosen][1]
        gain_recall, gain_mrr = new["recall_at_3"] - cur["recall_at_3"], new["mrr"] - cur["mrr"]
        if gain_recall >= MARGIN - EPS or (abs(gain_recall) <= MARGIN + EPS and gain_mrr >= MARGIN - EPS):
            chosen = method
    return chosen, best[chosen][0]


def _thresholds(scores: dict[str, float]) -> list[float]:
    values = sorted(set(scores.values()))
    return [(a + b) / 2 for a, b in zip(values, values[1:])]


def _best_threshold(scores: dict[str, float], qs: list[dict]) -> tuple[float, float] | None:
    """(false_answer, threshold): the lowest false-answer rate with false refusal at or under its ceiling; tie: the lower threshold."""
    feasible = []
    for t in _thresholds({q["id"]: scores[q["id"]] for q in qs}):
        g = gate_metrics(scores, qs, t)
        if g["false_refusal"] <= THRESHOLDS["false_refusal"] + EPS:
            feasible.append((g["false_answer"], t))
    return min(feasible) if feasible else None


def tune_gate(scores_by_signal: dict[str, dict[str, float]], qs: list[dict], method: str) -> tuple[str, float]:
    """Gate rule chosen by the owner on 2026-11-12, replacing the plan's equal-weight cost (see the decision record)."""
    _tuning_only(qs)
    best = {s: b for s, scores in scores_by_signal.items() if (b := _best_threshold(scores, qs)) is not None}
    if not best:
        raise ValueError("no threshold keeps tuning false refusal under its ceiling")
    prefer = "bm25_top" if method == "keyword" else "cosine_top"
    signal = min(best, key=lambda s: (best[s][0], s != prefer))
    return signal, best[signal][1]


def all_gate_scores(index: Index, qs: list[dict], instruct: bool | None = None) -> dict[str, dict[str, float]]:
    saved = search.QUERY_INSTRUCTION_ON
    if instruct is not None:
        search.QUERY_INSTRUCTION_ON = instruct
    try:
        return {s: {q["id"]: search.gate_score(index, q["question"], TIER, s) for q in qs} for s in ("bm25_top", "cosine_top")}
    finally:
        search.QUERY_INSTRUCTION_ON = saved


def evaluate(index: Index, qs: list[dict]) -> dict:
    """Score the constants in search.py: ranking metrics, gate metrics, a per-kind breakdown and p50 latency."""
    rankings = {q["id"]: [p for p, _ in search.rank(index, q["question"], TIER, 10)] for q in _answerable(qs)}
    scores = {q["id"]: search.gate_score(index, q["question"], TIER, search.GATE_SIGNAL) for q in qs}
    report = {**retrieval_metrics(rankings, qs), **gate_metrics(scores, qs, search.GATE_THRESHOLD), "n": len(qs)}
    report["by_kind"] = {}
    by_id = {q["id"]: q for q in qs}
    for kind in KINDS:
        sub = [q for q in qs if q["kind"] == kind]
        row = {"n": len(sub), "refused": _rate([scores[q["id"]] < search.GATE_THRESHOLD for q in sub])}
        if kind not in UNANSWERABLE:
            row.update(retrieval_metrics(rankings, sub))
            row["misses_at_3"] = [q["id"] for q in sub if retrieval_metrics(rankings, [q])["recall_at_3"] < 1]
            # a miss whose label text sits in a top-3 passage of another document: the fact appears in two documents
            row["misses_answered_by_other_doc"] = [
                qid for qid in row["misses_at_3"]
                if any(p.doc_id not in by_id[qid]["docs"] and all(s.lower() in p.text.lower() for s in by_id[qid]["must_contain"])
                       for p in rankings[qid][:3])]
        report["by_kind"][kind] = row
    timings = []
    for q in qs:
        start = time.perf_counter()
        search.search(index, q["question"], TIER)
        timings.append((time.perf_counter() - start) * 1000)
    report["p50_search_ms"] = round(statistics.median(timings), 2)
    report["counts"] = {"recall_at_3": [round(report["recall_at_3"] * len(_answerable(qs))), len(_answerable(qs))],
                        **gate_counts(scores, qs, search.GATE_THRESHOLD)}
    return report


def gate_counts(scores: dict[str, float], qs: list[dict], threshold: float) -> dict[str, list[int]]:
    """gate_metrics as [count, denominator] pairs, so every published rate carries its sample size."""
    groups = {"false_refusal": [q for q in qs if q["kind"] not in UNANSWERABLE],
              "false_answer_near_miss": [q for q in qs if q["kind"] == "near_miss"],
              "false_answer_out_of_scope": [q for q in qs if q["kind"] == "out_of_scope"],
              "false_answer": [q for q in qs if q["kind"] in UNANSWERABLE]}
    hit = {"false_refusal": lambda s: s < threshold}
    return {name: [sum(hit.get(name, lambda s: s >= threshold)(scores[q["id"]]) for q in group), len(group)]
            for name, group in groups.items()}


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval for k successes in n trials."""
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


def frozen_commit(cwd: Path = ROOT) -> str:
    """HEAD of a clean working tree; raises on uncommitted or untracked changes, so a result always names its code."""
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True, timeout=30).stdout.strip()
    if git("status", "--porcelain"):
        raise RuntimeError("refusing to measure held-out: the working tree has uncommitted changes")
    return git("rev-parse", "HEAD")


def misses(report: dict) -> list[str]:
    return [m for m, limit in THRESHOLDS.items() if (report[m] < limit if m in FLOORS else report[m] > limit)]


def tuning_run(index: Index, qs: list[dict]) -> dict:
    tuning = [q for q in qs if q["split"] == "tuning"]
    comparison = compare(index, tuning)
    method, instruct = choose_method(comparison)
    scores = all_gate_scores(index, tuning, instruct)
    signal, threshold = tune_gate(scores, tuning, method)
    gate = {}
    for s in scores:
        if (b := _best_threshold(scores[s], tuning)) is not None:
            gate[s] = {"threshold": b[1], **gate_metrics(scores[s], tuning, b[1]), "counts": gate_counts(scores[s], tuning, b[1])}
    return {"comparison": comparison, "gate_by_signal": gate,
            "recommended": {"METHOD": method, "QUERY_INSTRUCTION_ON": instruct, "GATE_SIGNAL": signal, "GATE_THRESHOLD": threshold}}


def _build() -> tuple[Index, float]:
    from synapse.knowledge.embed import BgeEmbedder, model_dir   # the embedder stays for this script whatever ships
    bge = BgeEmbedder(model_dir())
    start = time.perf_counter()
    index = Index.build(load_corpus(DOCS, bge.count_tokens), bge)
    return index, round(time.perf_counter() - start, 2)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=("tuning", "heldout"), required=True)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    commit = None
    if args.split == "heldout":
        try:
            commit = frozen_commit()
        except RuntimeError as err:
            print(err)
            return 2
    index, build_seconds = _build()
    qs = load_questions()
    tuning = tuning_run(index, qs)
    out = {"index_build_seconds": build_seconds, "passages": len(index), "tuning": tuning}
    print(f"{'variant':20} recall@3   MRR   (tuning split, {sum(q['split'] == 'tuning' for q in qs)} questions)")
    for name, r in tuning["comparison"].items():
        print(f"{name:20} {r['recall_at_3']:.3f}   {r['mrr']:.3f}")
    for signal, g in tuning["gate_by_signal"].items():
        print(f"gate {signal}: threshold {g['threshold']:.4f}, false refusal {g['false_refusal']:.3f}, "
              f"near-miss through {g['false_answer_near_miss']:.3f}, out-of-scope through {g['false_answer_out_of_scope']:.3f}")
    print("recommended:", json.dumps(tuning["recommended"]))
    status = 0
    if args.split == "heldout":
        current = {"METHOD": search.METHOD, "QUERY_INSTRUCTION_ON": search.QUERY_INSTRUCTION_ON,
                   "GATE_SIGNAL": search.GATE_SIGNAL, "GATE_THRESHOLD": search.GATE_THRESHOLD}
        report = evaluate(index, [q for q in qs if q["split"] == "heldout"])
        out.update({"commit": commit, "constants": current, "heldout": report, "thresholds": THRESHOLDS, "missed": misses(report)})
        print("constants:", json.dumps(current))
        print(json.dumps(report, indent=2))
        print("missed:", out["missed"] or "none")
        status = 1 if out["missed"] else 0
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
