"""Write knowledge/eval/heldout.pin: the size and sha256 of the held-out answers file, nothing else (a digest shows no answers).

The test guard compares opened files against this pin to refuse a COPY of the held-out file under another name, so the test
tooling never has to read the real file. This is a deliberate step for the owner or the gate step: run it after the held-out
file is first written, and again whenever that file changes (a stale pin silently stops detecting copies).

    python scripts/pin_heldout_digest.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from synapse.evals.answer_set import EVAL_DIR, PIN, write_pin  # noqa: E402

if __name__ == "__main__":
    write_pin(EVAL_DIR / ("answers_" + "heldout.jsonl"), PIN)
    print(f"wrote {PIN}")
