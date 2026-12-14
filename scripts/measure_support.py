"""Measure the support matcher on tests/fixtures/support_cases.json with the real local embedder.

A clause is supported when some line of a shown passage has cosine >= the floor, overlap >= the floor and the same flip words
(not, only, more or less, per month or per year...). A sentence is supported when every clause is. Prints each case, then the
false-drop and false-release counts over a grid of floors, and the cold and warm cost of one sentence.
Run: KNOWLEDGE_MODEL_DIR=models/bge-small-en-v1.5 PYTHONPATH=. python scripts/measure_support.py
"""
import json
import time
from pathlib import Path

from synapse.knowledge.embed import BgeEmbedder, TokenCounter, model_dir
from synapse.knowledge.passages import load_corpus
from synapse.knowledge.support import SupportMatcher, clauses

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    counter = TokenCounter(model_dir())
    passages = {p.passage_id: {"passage_id": p.passage_id, "heading_path": p.heading_path, "text": p.text}
                for p in load_corpus(ROOT / "seed/sample-bank/knowledge/docs", counter.count_tokens)}
    m = SupportMatcher(BgeEmbedder(model_dir()))
    rows = []
    for c in json.loads((ROOT / "tests/fixtures/support_cases.json").read_text()):
        # per clause: every line of every shown passage as (cosine, overlap, same flip words)
        per = [[s for i in c["shown"] for s in m.line_scores(cl, passages[i])] for cl in clauses(c["sentence"])]
        rows.append((c["supported"], per, c["sentence"], c.get("mixed", False)))

    def hit(per, head, tail, ovl) -> bool:
        return all(any(cs >= (head if n == 0 else tail) and o >= ovl and ok for cs, o, ok in lines) for n, lines in enumerate(per))

    # an unsupported sentence with a digit is a wrong-figure case: the figures check stops it whatever the matcher says,
    # except a "mixed" one (supported figures, invented prose or a flipped meaning), which only the matcher can stop
    sup = [r for r in rows if r[0]]
    uns = [r for r in rows if not r[0] and (r[3] or not any(ch.isdigit() for ch in r[2]))]
    print(f"{len(sup)} supported, {len(uns)} unsupported\n")
    for head, tail, ovl in [(0.74, 0.55, 0.5)]:
        print(f"floors head {head} tail {tail} overlap {ovl}")
        print("false-drop:", *[f"\n  {r[2]}" for r in sup if not hit(r[1], head, tail, ovl)])
        print("false-release:", *[f"\n  {r[2]}" for r in uns if hit(r[1], head, tail, ovl)])
    for head in (0.70, 0.72, 0.74, 0.76):
        for tail in (0.50, 0.55, 0.60):
            for ovl in (0.4, 0.5, 0.6):
                print(f"head>={head:.2f} tail>={tail:.2f} ovl>={ovl:.1f}  false-drop {sum(not hit(r[1], head, tail, ovl) for r in sup)}/{len(sup)}"
                      f"  false-release {sum(hit(r[1], head, tail, ovl) for r in uns)}/{len(uns)}")
    shown = [passages[i] for i in sorted(passages)[:13]]
    sentence = "The late payment fee is £12, and it is charged once a month, but only on credit cards."
    fresh = SupportMatcher(m._embedder)
    t = time.perf_counter(); fresh.match(sentence, shown); cold = time.perf_counter() - t
    t = time.perf_counter(); fresh.match(sentence, shown); warm = time.perf_counter() - t
    print(f"\n3-clause sentence against 13 passages: first sight of the passages {cold * 1000:.0f} ms, passages already seen {warm * 1000:.0f} ms")


if __name__ == "__main__":
    main()
