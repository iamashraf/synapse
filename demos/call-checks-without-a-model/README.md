# call-checks-without-a-model: transcript checks that need no model

> Status: not recorded. Authored 2026-11-30 and never run: no live take, no fixture dry run. The spec and the narration are written against the current product. Times are filled in after the first accepted take.

Two deterministic checks read a finished call transcript: seven naturalness checks, and one rule that the model never announces a transfer in its own words. No model, no network, no stack, nothing written. Each screen is one real command and its real output, drawn on a plain page (the pattern of [prompt-promotion-gate](../prompt-promotion-gate/README.md)). Not a live terminal. The spec runs every command off camera first. One seat: the operator's terminal. About 0.75 minutes, 13 narrated lines (148 words).

## Current product

Written against the current product (`synapse/evals/naturalness.py` and `transfer_speech.py`). The commands run on the committed fixtures in `tests/fixtures/naturalness` and a hand-written transcript, so the demo needs no recorded call.

## What it shows

| Chapter | On screen | Function ids |
|---|---|---|
| 1 Naturalness | `python -m synapse.evals.naturalness` on `good.json` (seven PASS lines), `bad_duplicate_2s.json` (FAIL 2, with the quote) and `bad_digits.json` (FAIL 6) | EV7 |
| 2 Speech before a transfer | `check_no_speech_before_transfer` on a clean hand-off (passes) and on a call where the model speaks first (fails, with its words) | EV7 |

The spec asserts before the marker: the good call exits 0 with no FAIL line, the repeat call exits 1 with `FAIL 2`, the digits call exits 1 with `FAIL 6`, the clean hand-off prints True and the model-first call prints False with its quote.

## What it does not show

- A model grading answers: see [eval-gate-and-loop](../eval-gate-and-loop/README.md).
- A live call checked as it happens, or the observer service.

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| Nothing. No model call, no file written | - | None |

## Prerequisites

- The repo's `.venv`. The spec runs `.venv/bin/python` in `DEMO_REPO`; from a worktree set `DEMO_REPO` to it and `DEMO_PY` to the main checkout's python.
- Narration clips: `scripts/demo_narration.sh call-checks-without-a-model`.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/call-checks-without-a-model
scripts/demo_narration.sh call-checks-without-a-model
cd e2e && npx playwright test -c demo/playwright.config.mjs --headed demo/call-checks-without-a-model.spec.mjs
cd .. && node scripts/demo_narrated_mux.mjs $D demos/call-checks-without-a-model/call-checks-without-a-model-demo.mp4 --seat operator=$D/operator.webm
python3 scripts/check_demo_assets.py
# dry run offline (no command runs), from e2e/: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test ... (fixture console up: cd synapse/console/web && npm run dev:shots)
```
