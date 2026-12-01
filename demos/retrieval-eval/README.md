# retrieval-eval: retrieval variants against held-out thresholds

> Status: not recorded. Authored 2026-11-30 and never run: no live take, no fixture dry run. The spec and the narration are written against the current product. Times are filled in after the first accepted take.

Five retrieval variants are compared on the tuning questions. The chosen one is then scored once on the held-out questions against five fixed thresholds. No model is called: only the local embedder runs. Each screen is one real command and its real output, drawn on a plain page (the pattern of [prompt-promotion-gate](../prompt-promotion-gate/README.md)). Not a live terminal. The spec runs every command off camera first. One seat: the operator's terminal. About 1 minutes, 13 narrated lines (152 words).

## Current product

Written against the current product (`scripts/eval_retrieval.py`). On 2026-11-30 the held-out read exited 1: it missed `false_answer_out_of_scope` (0.20 against 0.10) and `false_answer_near_miss` (0.79 against 0.50). The narration names no outcome, so the take reads true either way. Whether to record and approve a take that shows a miss is the owner's call.

## What it shows

| Chapter | On screen | Function ids |
|---|---|---|
| 1 The bar | The five `THRESHOLDS` from `scripts/eval_retrieval.py` | KN11 |
| 2 Five variants | `--split tuning`: recall@3 and MRR for keyword, vector, vector_noinstruct, fused and fused_noinstruct; the recommended constants | KN11 |
| 3 The held-out read | `--split heldout`: the constants, each metric, and the `missed:` line when a threshold is missed | KN11 |

The spec asserts before the marker: `DEMO_REPO` is clean (the held-out read refuses a dirty tree), five thresholds print, the tuning run exits 0 and lists keyword, vector and fused, and the held-out run exits 0 or 1 with every metric printed.

## What it does not show

- Answers judged by a model: see [eval-gate-and-loop](../eval-gate-and-loop/README.md).
- The console Answers page.
- A fix for a missed threshold.

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| Nothing. Local embedder only; no file written | - | None |

## Prerequisites

- `DEMO_REPO` is a clean checkout of main with `models/bge-small-en-v1.5` present. A worktree needs `ln -s ~/github_space/synapse/models models` (`models/` is git-ignored, so the tree stays clean) and `DEMO_PY` set to a python with the repo's dependencies.
- Narration clips: `scripts/demo_narration.sh retrieval-eval`.

## Owner steps

1. Decide whether a take that shows a held-out miss may be recorded and approved.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/retrieval-eval
scripts/demo_narration.sh retrieval-eval
cd e2e && DEMO_CONFIRM=1 DEMO_REPO=$HOME/synapse-run/gate-demo DEMO_PY=$HOME/github_space/synapse/.venv/bin/python npx playwright test -c demo/playwright.config.mjs --headed demo/retrieval-eval.spec.mjs
cd .. && node scripts/demo_narrated_mux.mjs $D demos/retrieval-eval/retrieval-eval-demo.mp4 --seat operator=$D/operator.webm
python3 scripts/check_demo_assets.py
# dry run offline (no command runs), from e2e/: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test ... (fixture console up: cd synapse/console/web && npm run dev:shots)
```
