"""Measure the support matcher on tests/fixtures/support_cases.json with the real local embedder.

Prints each case's (cosine, overlap) and the false-drop and false-release counts over a grid of floors.
Run: KNOWLEDGE_MODEL_DIR=models/bge-small-en-v1.5 PYTHONPATH=. python scripts/measure_support.py
"""
import json
from pathlib import Path

from synapse.knowledge.embed import BgeEmbedder, TokenCounter, model_dir
from synapse.knowledge.passages import load_corpus
from synapse.knowledge.support import SupportMatcher, clauses

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    counter = TokenCounter(model_dir())
    corpus = {p.passage_id: {"passage_id": p.passage_id, "heading_path": p.heading_path, "text": p.text}
              for p in load_corpus(ROOT / "seed/sample-bank/knowledge/docs", counter.count_tokens)}
    m = SupportMatcher(BgeEmbedder(model_dir()))
    rows = []
    for c in json.loads((ROOT / "tests/fixtures/support_cases.json").read_text()):
        # each clause is scored against its best shown passage: (head cosine, weakest tail cosine, weakest overlap)
        per = [max((m.scores(cl, corpus[i]) for i in c["shown"]), key=lambda s: s[0] + s[1]) for cl in clauses(c["sentence"])]
        best = (per[0][0], min((x[0] for x in per[1:]), default=1.0), min(x[1] for x in per))
        rows.append((c["supported"], *best, c["sentence"], c.get("mixed", False)))
        print(f"{'SUP' if c['supported'] else 'uns'} head={best[0]:.3f} tail={best[1]:.3f} ovl={best[2]:.2f}  {c['sentence']}")
    print()
    # an unsupported sentence with a digit is a wrong-figure case: the figures check stops it whatever the matcher says,
    # except a "mixed" one (supported figures, invented prose), which only the matcher can stop
    sup = [r for r in rows if r[0]]
    uns = [r for r in rows if not r[0] and (r[5] or not any(ch.isdigit() for ch in r[4]))]
    print(f"\n{len(sup)} supported, {len(uns)} unsupported prose-only")
    for cos in (0.70, 0.72, 0.74, 0.76):
        for tail in (0.0, 0.50, 0.55, 0.60, 0.65, 0.74):
            for ovl in (0.4, 0.5, 0.6):
                ok = lambda r: r[1] >= cos and r[2] >= tail and r[3] >= ovl
                print(f"head>={cos:.2f} tail>={tail:.2f} ovl>={ovl:.1f}  false-drop {sum(not ok(r) for r in sup)}/{len(sup)}"
                      f"  false-release {sum(ok(r) for r in uns)}/{len(uns)}")


if __name__ == "__main__":
    main()
