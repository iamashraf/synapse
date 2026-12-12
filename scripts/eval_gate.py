"""The CI gate for knowledge answers. Exit 0 all targets met and everything graded, 1 a target missed (or a case hard-failed),
2 nothing missed but something is ungraded (a judge or Claude outage is never a pass; a judged metric over fewer graded cases than
released answers is ungraded too), 3 the script crashed (not a verdict on the answers).

  Stage 1, no Claude: the spent 8a retrieval split as a regression, then recall@3 and MRR on the chosen set.
  Stage 2: every question through the worker's search, prompt and KnowledgeCheck (synapse.evals.answers).
  Stage 3: the Claude judge, unless --no-judge.

  --set tune      the tuning questions (default); --sample N takes the first N in id order
  --set heldout   the held-out questions, once, from a clean commit; --no-judge, --sample, --cap and --json are refused
  --cache         no Claude: the semantic answer cache's wrong-hit rate on this set's hard negatives; exit 1 when its 95% upper bound
                  at the default similarity passes 1%. The held-out read is one-shot like the answers gate (--no-judge etc. refused)
  --estimate      print the request and token estimate for the full tuning run and stop (reads the tuning file only)
  --client fake   tests only: the caller injects the SDK; a real client is built only without this flag
  --channel voice a closable voice call: below the floor the model sees a "no passages" note (it may end_call) instead of
                  the refusal in code; adds five goodbyes and prints the below-floor counts (not gated). Default chat.
"""
import argparse
import json
import math
import sys
import traceback
import uuid
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # run as a script
from scripts.eval_retrieval import FLOORS, THRESHOLDS as RETRIEVAL_FLOORS, _build, evaluate, frozen_commit, load_questions, retrieval_metrics  # noqa: E402
from synapse.evals.answer_set import EVAL_DIR, TUNE, UNANSWERABLE, load_set  # noqa: E402
from synapse.evals.answers import (THRESHOLDS, answer_metrics, answer_question, below_floor_report, case_record, gate_exit,  # noqa: E402
                                   goodbye_questions, in_process_search, judge_answer, retrieval_metric)
from synapse.evals.cache_pairs import measure  # noqa: E402
from synapse.evals.client import ClaudeClient  # noqa: E402
from synapse.evals.harness import Outcome  # noqa: E402
from synapse.knowledge import search  # noqa: E402
from synapse.knowledge.settings import RetrievalSettings  # noqa: E402
from synapse.knowledge.trim import PASSAGE_TOKEN_CAP  # noqa: E402

HELDOUT = EVAL_DIR / "answers_heldout.jsonl"
GATED_8A = ("recall_at_3", "mrr", "false_refusal")
PASS_THROUGH = ("false_answer_out_of_scope", "false_answer_near_miss")   # printed, never gated
# requests and tokens per question:
# prompt development 750 requests and 1.6M tokens over 3 runs of about 210; the judged runs 1,000 requests and 1.6M over 200
PER_QUESTION = {"answers only": (1.2, 2_540), "answers and judge": (5.0, 8_000)}
CACHE_WRONG_HIT_MAX = 0.01
BAR = {True: "<=", False: ">="}


def _counter():
    from synapse.knowledge.embed import TokenCounter, model_dir   # the service's own counter: passages trim as they do there
    return TokenCounter(model_dir()).count_tokens


def estimate() -> int:
    qs = load_set(TUNE)   # the tuning file only
    kinds = ", ".join(f"{k} {sum(q.kind == k for q in qs)}" for k in dict.fromkeys(q.kind for q in qs))
    print(f"tuning set: {len(qs)} questions ({kinds})")
    for name, (calls, tokens) in PER_QUESTION.items():
        print(f"{name:18} about {math.ceil(len(qs) * calls):,} requests, about {math.ceil(len(qs) * tokens):,} tokens "
              f"({calls} requests and {tokens:,} tokens per question)")
    print("From the plan's run table, not a measurement. An upper bound: a question the search refuses makes no request. "
          "Stage 1 makes none.")
    return 0


def _embedder():
    from synapse.knowledge.embed import BgeEmbedder, model_dir
    return BgeEmbedder(model_dir())


def cache_stage(qs, out: dict) -> int:
    """The default similarity is gated; the sweep shows where the tuning set would put it."""
    embedder, default = _embedder(), RetrievalSettings().cache_similarity
    got = measure(qs, lambda texts: embedder.embed(texts, query=True), sorted({0.9, 0.92, 0.94, 0.96, 0.98, default}))
    print(f"cache: {got['stored']} stored questions, {got['negatives']} hard negatives, {got['paraphrases']} paraphrase pairs")
    for sim, r in got["by_similarity"].items():
        print(f"  similarity {sim:.2f}: wrong hits {r['wrong_hits']} rate {r['wrong_hit_rate']:.4f} upper {r['upper_95']:.4f}, paraphrase hits {r['paraphrase_hits']}")
    gated = got["by_similarity"][default]
    out["cache"] = {"default": default, **got}
    print(f"cache gate at {default}: upper bound {gated['upper_95']:.4f} vs {CACHE_WRONG_HIT_MAX}")
    return 0 if gated["upper_95"] <= CACHE_WRONG_HIT_MAX else 1


def stage1(index, qs, out: dict) -> list[str]:
    """No Claude. The 8a regression, then the chosen set's retrieval. Returns the metrics that missed."""
    report = evaluate(index, [q for q in load_questions() if q["split"] == "heldout"])
    miss = [m for m in GATED_8A if (report[m] < RETRIEVAL_FLOORS[m] if m in FLOORS else report[m] > RETRIEVAL_FLOORS[m])]
    print("stage 1: 8a retrieval regression (spent split, not tuned on): "
          + ", ".join(f"{m} {report[m]:.3f}" for m in GATED_8A) + f"; missed: {miss or 'none'}")
    for m in PASS_THROUGH:
        print(f"  {m} {report[m]:.3f}: recorded miss, lenient rule (owner, 2026-11-12); not gated")
    answerable = [q for q in qs if q.kind not in UNANSWERABLE]
    rankings = {q.id: [p for p, _ in search.rank(index, q.question, "verified", 10)] for q in answerable}
    got = retrieval_metrics(rankings, [q.model_dump() for q in qs])
    n, k = len(answerable), round(got["recall_at_3"] * len(answerable))
    metrics = {"recall_at_3": retrieval_metric("recall_at_3", got["recall_at_3"], k, n), "mrr": retrieval_metric("mrr", got["mrr"], None, n)}
    print(f"stage 1: this set's retrieval: recall_at_3 {got['recall_at_3']:.3f} ({k}/{n}), mrr {got['mrr']:.3f}")
    out.update({"retrieval_8a": {m: report[m] for m in (*GATED_8A, *PASS_THROUGH)}, "retrieval_set": metrics})
    return [*(f"8a {m}" for m in miss), *(m for m, v in metrics.items() if v["value"] is not None and v["value"] < v["target"])]


def table(metrics: dict) -> None:
    print(f"{'metric':30} {'target':>9} {'value':>8} {'k/n':>9}  95% interval")
    for name, m in metrics.items():
        value = "ungraded" if m["value"] is None else f"{m['value']:.3f}" if m["value"] < 100 else f"{m['value']:.0f}"
        kn = f"{m['k']}/{m['n']}" if m["k"] is not None else f"n={m['n']}"
        interval = f"{m['interval'][0]:.3f} to {m['interval'][1]:.3f}" if m["interval"] else ""
        print(f"{name:30} {BAR[m['ceiling']]}{m['target']:>7g} {value:>8} {kn:>9}  {interval}")


def main(argv: list[str], sdk=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--set", choices=("tune", "heldout"), default="tune")
    parser.add_argument("--no-judge", action="store_true")
    parser.add_argument("--cap", type=int, default=PASSAGE_TOKEN_CAP)
    parser.add_argument("--sample", type=int)
    parser.add_argument("--budget", type=int, default=2_000_000)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--client", choices=("real", "fake"), default="real")
    parser.add_argument("--estimate", action="store_true")
    parser.add_argument("--cache", action="store_true")
    parser.add_argument("--channel", choices=("chat", "voice"), default="chat")   # voice: a closable call (answers.answer_question)
    args = parser.parse_args(argv)
    if args.estimate:
        return estimate()
    heldout = args.set == "heldout"
    commit = None
    if heldout:
        if args.no_judge or args.sample or args.cap != PASSAGE_TOKEN_CAP or args.json:
            print("refused: --no-judge, --sample and --cap are tuning knobs, and --json would write held-out text out; "
                  "the held-out read is whole, judged and printed only")
            return 1
        try:
            commit = frozen_commit()
        except RuntimeError as err:
            print(err)
            return 1
    if args.client == "fake" and sdk is None:
        print("refused: --client fake needs an injected SDK (tests only)")
        return 2
    qs = sorted(load_set(HELDOUT, heldout=True) if heldout else load_set(TUNE), key=lambda q: q.id)
    if args.sample:
        qs = qs[:args.sample]
    run_id = uuid.uuid4().hex
    out: dict = {"run_id": run_id, "set": args.set, "commit": commit, "cap": args.cap, "questions": len(qs)}
    print(f"run {run_id}: set {args.set}, {len(qs)} questions, cap {args.cap}")

    def finish(code: int, **more) -> int:
        out.update(more, exit=code)
        if args.json:
            args.json.parent.mkdir(parents=True, exist_ok=True)
            args.json.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
        return code

    if args.cache:
        return finish(cache_stage(qs, out))
    index, _ = _build()
    if missed := stage1(index, qs, out):
        print(f"gate: stage 1 missed {missed}; no model was called")
        return finish(1, missed=missed)
    if sdk is not None:
        client = ClaudeClient(args.budget, sdk)
    else:  # answers on the voice role's entry, verdicts on eval.judge's (a stronger tier)
        from synapse.evals.regate import graded_client
        client = graded_client(None, args.budget)
    search_fn, today = in_process_search(index, _counter(), args.cap), date.today()
    results, voice = [], args.channel == "voice"
    for i, q in enumerate(qs, 1):
        results.append(answer_question(client, q, search_fn, today, closable=voice))
        if i % 25 == 0 or i == len(qs):
            print(f"answered {i}/{len(qs)}")
    goodbyes = [answer_question(client, q, search_fn, today, closable=True) for q in goodbye_questions()] if voice else []
    if not args.no_judge:
        results = [judge_answer(client, r) for r in results]
    metrics = {**out["retrieval_set"], **answer_metrics(results, qs)}
    table({n: metrics[n] for n in THRESHOLDS if n in metrics})
    if voice:   # printed, not gated: the targets for this path are the owner's to set
        out["below_floor"] = below_floor_report(results + goodbyes)
        print("voice below the floor: " + ", ".join(f"{k} {c}/{n}" for k, (c, n) in out["below_floor"].items()))
    ungraded = sum(r.judged == Outcome.UNGRADED or r.status == "unavailable" for r in results)
    if ungraded:
        print(f"UNGRADED: {ungraded} cases (judge or Claude unavailable{', or not judged' if args.no_judge else ''}); not a pass")
    code = gate_exit(metrics, results)
    hard = sum(r.status == "hard_fail" or r.judged == Outcome.HARD_FAIL for r in results)
    print(f"gate: exit {code}; hard fails {hard}; tokens used {client.used} of {args.budget}")
    return finish(code, metrics=metrics, tokens_used=client.used, budget=args.budget, ungraded=ungraded,
                  cases=[case_record(r, run_id) for r in results + goodbyes])


def cli(argv: list[str], sdk=None) -> int:
    try:
        return main(argv, sdk)
    except Exception as err:  # the type and the frames, no message: a crash is not "target missed"
        where = "".join(f"\n  {Path(f.filename).name}:{f.lineno} {f.name}" for f in traceback.extract_tb(err.__traceback__))
        print(f"crashed: {type(err).__name__}{where}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(cli(sys.argv[1:]))
