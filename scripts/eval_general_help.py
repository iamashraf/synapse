"""General-help retrieval check, offline (local bge only). Scores each short question with the shipped gate signal against the hard floor.
Hit = gate score >= floor and an expected doc in the top 3. Negative set must all refuse (score < floor)."""
import json
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from synapse.knowledge import search  # noqa: E402
from scripts.eval_retrieval import DOCS, ROOT, TIER, _build  # noqa: E402


def load(name):
    return [json.loads(x) for x in (ROOT / "knowledge" / "eval" / name).read_text().splitlines() if x.strip()]


def main() -> int:
    index, _ = _build()
    floor = search.GATE_FLOOR
    pos, neg = load("general_help.jsonl"), load("general_help_negative.jsonl")
    hits, scores = 0, []
    for q in pos:
        s = search.gate_score(index, q["question"], TIER, search.GATE_SIGNAL)
        top = [p.doc_id for p, _ in search.rank(index, q["question"], TIER, 3)]
        ok = s >= floor and any(d in top for d in q["docs"])
        hits += ok
        scores.append(s)
        print(f"{'ok  ' if ok else 'MISS'} {s:.3f} {q['question']!r} top={top[:2]}")
    print(f"hit {hits}/{len(pos)}  score min {min(scores):.3f} median {statistics.median(scores):.3f} max {max(scores):.3f} floor {floor:.4f}")
    leaks = 0
    for q in neg:
        s = search.gate_score(index, q["question"], TIER, search.GATE_SIGNAL)
        leaks += s >= floor
        print(f"{'LEAK' if s >= floor else 'ref '} {s:.3f} {q['question']!r}")
    print(f"negative leaks {leaks}/{len(neg)}")
    return int(hits < len(pos) or leaks > 0)


if __name__ == "__main__":
    sys.exit(main())
