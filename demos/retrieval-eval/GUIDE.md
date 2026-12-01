# Retrieval eval: do it by hand

These steps run the retrieval eval from a terminal in a clean checkout. Everything is free and offline.

## Before you start

- A clean checkout of main (`git status --short` prints nothing) with `models/` linked in.

## Steps

1. Run `.venv/bin/python -c "from scripts.eval_retrieval import THRESHOLDS; print(THRESHOLDS)"`. Expect five thresholds.
2. Run `.venv/bin/python scripts/eval_retrieval.py --split tuning`. Expect a table: keyword 0.632 / 0.574, vector 0.947 / 0.871, vector_noinstruct, fused 0.974 / 0.834, fused_noinstruct, then `gate ...` and `recommended: {...}` lines.
3. Run `.venv/bin/python scripts/eval_retrieval.py --split heldout`. It prints the table again, the `constants:`, then the metrics as JSON. Exit code 0 means every threshold is met. Exit code 1 prints `missed: [...]`.

## Reset

Nothing to reset.
