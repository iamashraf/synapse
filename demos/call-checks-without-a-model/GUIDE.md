# Call checks without a model: do it by hand

These steps run the checks from a terminal in the repo root. Everything is free and offline.

## Before you start

- The repo's `.venv` exists.

## Steps

1. Run `.venv/bin/python -m synapse.evals.naturalness tests/fixtures/naturalness/good.json`. Expect seven `PASS` lines (checks 1 to 7).
2. Run it on `tests/fixtures/naturalness/bad_duplicate_2s.json`. Expect `FAIL 2 no duplicate sentence within 2 s` and the quote `turn 3: Your card is frozen.`. Exit code 1.
3. Run it on `tests/fixtures/naturalness/bad_digits.json`. Expect `FAIL 6 no digits asked aloud`.
4. Check the transfer rule: in `.venv/bin/python` import `check_no_speech_before_transfer` from `synapse.evals.transfer_speech`. Run it on a caller turn, the model turn `Okay, let me pass you to the right team.` and the fixed line from `synapse.workers.lines.transfer_line`. Expect `passed False` with the model sentence as evidence. Without the model turn it passes.

## Reset

Nothing to reset.
