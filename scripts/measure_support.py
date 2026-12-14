"""Measure the support matcher on tests/fixtures/support_cases.json with the real local embedder.

Prints each case's (cosine, overlap) and the false-drop and false-release counts over a grid of floors.
Run: KNOWLEDGE_MODEL_DIR=models/bge-small-en-v1.5 PYTHONPATH=. python scripts/measure_support.py
"""
import json
from pathlib import Path

from synapse.knowledge.embed import BgeEmbedder, TokenCounter, model_dir
from synapse.knowledge.passages import load_corpus
from synapse.knowledge.support import SupportMatcher

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    counter = TokenCounter(model_dir())
    corpus = {p.passage_id: {"passage_id": p.passage_id, "heading_path": p.heading_path, "text": p.text}
              for p in load_corpus(ROOT / "seed/sample-bank/knowledge/docs", counter.count_tokens)}
    m = SupportMatcher(BgeEmbedder(model_dir()))
    rows = []
    for c in json.loads((ROOT / "tests/fixtures/support_cases.json").read_text()):
        best = max((m.scores(c["sentence"], corpus[i]) for i in c["shown"]), key=lambda s: s[0] + s[1])
        rows.append((c["supported"], *best, c["sentence"]))
        print(f"{'SUP' if c['supported'] else 'uns'} cos={best[0]:.3f} ovl={best[1]:.2f}  {c['sentence']}")
    # an unsupported sentence with a digit is a wrong-figure case: the figures check stops it whatever the matcher says
    sup, uns = [r for r in rows if r[0]], [r for r in rows if not r[0] and not any(ch.isdigit() for ch in r[3])]
    print(f"\n{len(sup)} supported, {len(uns)} unsupported prose-only")
    for cos in (0.60, 0.65, 0.68, 0.70, 0.72, 0.74, 0.76, 0.78, 0.80):
        for ovl in (0.0, 0.4, 0.5, 0.6, 0.7):
            drop = sum(not (r[1] >= cos and r[2] >= ovl) for r in sup)
            rel = sum(r[1] >= cos and r[2] >= ovl for r in uns)
            print(f"cos>={cos:.2f} ovl>={ovl:.1f}  false-drop {drop}/{len(sup)}  false-release {rel}/{len(uns)}")


if __name__ == "__main__":
    main()
