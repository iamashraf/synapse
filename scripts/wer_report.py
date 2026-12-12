"""Prints the candidate (argv[1], default parakeet) vs Whisper pass-bar table from results/wer/hyp-*.json. Pure host python, no model."""
import json
import statistics
import sys
from pathlib import Path

import wer_score as ws

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "results" / "wer"


def score_all(model: str, refs: dict, hyps: list) -> list:
    return [dict(ws.score_item(refs[h["item"]], h["text"]), model=model, tier=h["tier"], clip=h["clip"], kind=refs[h["item"]]["kind"],
                 ms=h["ms"]) for h in hyps]


def verdict(rows: list, cand: str = "parakeet") -> list:
    """Pass-bar conditions as (name, ok) pairs. rows carry model/tier/flags from score_all."""
    by = lambda m: [r for r in rows if r["model"] == m]  # noqa: E731
    p, w = by(cand), by("whisper")
    wf = {(r["tier"], r["clip"]) for r in w if not r["flip"]}
    conds = [("zero flips Whisper gets right", not any(r["flip"] and (r["tier"], r["clip"]) in wf for r in p))]
    for t in sorted({r["tier"] for r in rows}):
        pc = sum(r["critical_error"] for r in p if r["tier"] == t)
        wc = sum(r["critical_error"] for r in w if r["tier"] == t)
        conds.append((f"critical errors <= Whisper [{t}] ({pc} vs {wc})", pc <= wc))
    ps, wsw = sum(r["valid_swap"] for r in p), sum(r["valid_swap"] for r in w)
    conds.append((f"valid swaps <= Whisper ({ps} vs {wsw})", ps <= wsw))
    pw = sum(r["errors"] for r in p) / max(1, sum(r["n_ref"] for r in p))
    ww = sum(r["errors"] for r in w) / max(1, sum(r["n_ref"] for r in w))
    conds.append((f"overall WER at most 2 points worse ({pw:.1%} vs {ww:.1%})", pw - ww <= 0.02))
    pm, wm = statistics.median(r["ms"] for r in p), statistics.median(r["ms"] for r in w)
    conds.append((f"median decode <= half Whisper ({pm:.0f} vs {wm:.0f} ms)", pm <= wm / 2))
    return conds


def main(cand: str = "parakeet") -> None:
    refs = {i["id"]: i for i in json.loads((ROOT / "scripts" / "wer_refs.json").read_text())}
    rows = [r for m in (cand, "whisper") for r in score_all(m, refs, json.loads((OUT / f"hyp-{m}.json").read_text()))]
    tiers = sorted({r["tier"] for r in rows})
    print(f"{'tier':14}{'model':9}{'n':>5}{'crit':>6}{'crit_strict':>12}{'swap':>6}{'flip':>6}{'trap':>6}{'WER':>8}{'med ms':>8}")
    for t in tiers + ["ALL"]:
        for m in (cand, "whisper"):
            rs = [r for r in rows if r["model"] == m and (t == "ALL" or r["tier"] == t)]
            s = ws.summarise([dict(r, k=1) for r in rs], ("k",))[(1,)]
            print(f"{t:14}{m:9}{s['n']:>5}{s['critical_errors']:>6}{s['crit_strict']:>12}{s['valid_swaps']:>6}{s['flips']:>6}"
                  f"{s['trap_errors']:>6}{s['wer']:>8.1%}{s['median_ms']:>8.0f}")
    kinds = sorted({r["kind"] for r in rows})
    for t in ("say-clean", "ALL"):
        print(f"\nper kind [{t}]\n{'kind':12}{'model':9}{'n':>5}{'crit':>6}{'crit_strict':>12}{'flip':>6}")
        for k in kinds:
            for m in (cand, "whisper"):
                rs = [r for r in rows if r["model"] == m and r["kind"] == k and (t == "ALL" or r["tier"] == t)]
                print(f"{k:12}{m:9}{len(rs):>5}{sum(r['critical_error'] for r in rs):>6}"
                      f"{sum(r['crit_strict'] for r in rs):>12}{sum(r['flip'] for r in rs):>6}")
    print()
    for name, ok in verdict(rows, cand):
        print(("PASS  " if ok else "FAIL  ") + name)
    for m in (cand, "whisper"):
        print(f"flips {m}: " + ", ".join(f"{r['tier']}/{r['id']}" for r in rows if r["model"] == m and r["flip"]))


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    main(*sys.argv[1:2])
