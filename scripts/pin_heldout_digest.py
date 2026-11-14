"""Add or replace the held-out file's entry in knowledge/eval/heldout.pin: its name, size and sha256, nothing else.

The test guard compares opened files against this pin to refuse a COPY of the held-out file under another name, so the test
tooling never has to read the real file. A digest shows no answers.

A deliberate reader of the held-out file, run only by the owner or the gate step, never from a test, CI or another module (a
test asserts that nothing imports or references it). Re-run it whenever a held-out file changes: a stale pin stops detecting
copies (the size check in the guard install warns, or raises under SYNAPSE_PIN_STRICT=1).

It reads the file once, writes the pin atomically, and prints nothing from the file, not even the digest. It refuses to run
without a terminal unless `--yes` is given, so a CI step cannot run it by accident.

    python scripts/pin_heldout_digest.py            # the real file; --file and --pin point it elsewhere
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from synapse.evals.answer_set import EVAL_DIR, PIN, write_pin  # noqa: E402

HELDOUT = EVAL_DIR / "answers_heldout.jsonl"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--file", type=Path, default=HELDOUT)
    ap.add_argument("--pin", type=Path, default=PIN)
    ap.add_argument("--yes", action="store_true", help="run without a terminal (otherwise refused)")
    args = ap.parse_args(argv)
    if not args.yes and not sys.stdin.isatty():
        print("refusing to run without a terminal; pass --yes if this is deliberate", file=sys.stderr)
        return 2
    write_pin(args.file, args.pin)
    print(f"pin updated: {args.pin}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
