# eval-gate-and-loop: judged answers and the GEPA loop

> Status: not recorded. Authored 2026-11-30 and never run: no live take, no fixture dry run. The spec and the narration are written against the current product. Times are filled in after the first accepted take.

The eval gate answers a sample of knowledge questions through the real search and prompt, then has a judge grade them. A judge outage ends as ungraded, never as a pass. The GEPA loop then writes a candidate prompt and never activates it. Each screen is one real command and its real output, drawn on a plain page (the pattern of [prompt-promotion-gate](../prompt-promotion-gate/README.md)). Not a live terminal. The spec runs every command off camera first. One seat: the operator's terminal. About 2 minutes, 17 narrated lines (219 words).

## Current product

Written against the current product: `scripts/eval_gate.py` (exit 0 met, 1 missed, 2 ungraded, 3 crash) and `python -m synapse.evals.gepa` (ADR 0027). The plan's EV01 predates the answer gate; this demo covers both halves it names.

## What it shows

| Chapter | On screen | Function ids |
|---|---|---|
| 1 The answer gate | `scripts/eval_gate.py --estimate`, then `--set tune --sample 8`; the note "Exit N: 0 all targets met, 1 a target missed, 2 something ungraded" | EV1 |
| 2 An outage is not a pass | `pytest -v` on six fake-judge tests: judge down, resample outage, partial and total outage, CLI exit 2, harness outage | EV2 |
| 3 The improvement loop | The GEPA tests (never activates, hard cap, denylist, frozen lines); `python -m synapse.evals.gepa lost_card --budget-usd 2 --rounds 2 --live`; the registry states; `git status --short prompts/` | EV3 |

The spec asserts before the marker: the estimate line, the outage tests pass, the never-activates test is listed, the gate's exit is 0, 1 or 2, GEPA prints `proposed vN (candidate; gate and a person decide)`, exactly one version is still active and a candidate now exists. The narration names no gate outcome: it reads true for exit 0, 1 or 2.

## What it does not show

- The held-out answer set (`--set heldout`, read once from a clean commit).
- A prompt promotion: see [prompt-promotion-gate](../prompt-promotion-gate/README.md). Front door v007 is already active, so that demo's candidate state is out of date.
- A real judge outage. The outage is shown with fake judges in tests, not by taking the judge down.

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| A GEPA candidate version and a registry entry in `DEMO_GATE_REPO/prompts/` | Until discarded | `git -C $DEMO_GATE_REPO checkout -- prompts && git -C $DEMO_GATE_REPO clean -fd prompts` |
| Model credit: the gate run (8 questions, about 5 requests each, judge on sonnet) and GEPA (hard cap 2 USD; the code limit is 20) | Spent | Book it in the demo spend ledger. `e2e/demo/spend_gate.py` covers chat and voice only |

## Cost

The gate uses the worker's model for answers and `claude-judge` (sonnet) for grading; GEPA uses the agent's entry and the optimiser role. Dollar prices are not restated here: the rows are in `synapse/usage.py`.

| Step | Requests and tokens | Cost |
|---|---|---|
| 1 estimate, outage and GEPA tests | none | $0 |
| 2 gate, `--sample 8` | the tool estimates 1.2 requests and 2,540 tokens per question for answers only, 5.0 requests and 8,000 tokens with the judge: about 40 requests and 64,000 tokens | book it |
| 3 GEPA, `--budget-usd 2 --rounds 2` | a base score, up to two rewrites and their scores; stops before a step that would pass the budget | at most 2 USD (the code limit is 20) |

## Prerequisites

- `ant auth status` shows an active credential and the workspace has credit.
- A throwaway worktree of main with `.venv` and `models/` linked (the answer gate uses the local embedder): `git worktree add --detach ~/synapse-run/gate-demo main`, then `ln -s ~/github_space/synapse/.venv ~/synapse-run/gate-demo/.venv` and the same for `models`.
- The active `lost_card` prompt fails at least one of its own checks. If it passes all, GEPA stops with `no failures`, proposes nothing, and the spec fails after the spend. Set `DEMO_GEPA_AGENT` to another non-guard agent.
- Narration clips: `scripts/demo_narration.sh eval-gate-and-loop` (needs the stack's tts service).

## Owner steps

1. Approve the spend (a few USD at most).
2. After the take decide about the worktree's `prompts/`: keep the candidate for the gate, or discard it.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/eval-gate-and-loop
scripts/demo_narration.sh eval-gate-and-loop
cd e2e && DEMO_CONFIRM=1 DEMO_CREDIT_CONFIRM=1 DEMO_REPO=$HOME/synapse-run/gate-demo DEMO_GATE_REPO=$HOME/synapse-run/gate-demo npx playwright test -c demo/playwright.config.mjs --headed demo/eval-gate-and-loop.spec.mjs
cd .. && node scripts/demo_narrated_mux.mjs $D demos/eval-gate-and-loop/eval-gate-and-loop-demo.mp4 --seat operator=$D/operator.webm
python3 scripts/check_demo_assets.py
# dry run offline (no command runs), from e2e/: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test ... (fixture console up: cd synapse/console/web && npm run dev:shots)
```
