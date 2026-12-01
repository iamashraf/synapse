# regate-on-another-model: the active prompt graded on a new model

> Status: not recorded. Authored 2026-11-30 and never run: no live take, no fixture dry run. The spec and the narration are written against the current product. Times are filled in after the first accepted take.

A prompt is approved for the model it was tested on. Before another model may serve the same agent, `regate` grades the active prompt on that model, with a different model as judge, and records the verdict under the model. The active version never changes. Each screen is one real command and its real output, drawn on a plain page (the pattern of [prompt-promotion-gate](../prompt-promotion-gate/README.md)). Not a live terminal. The spec runs every command off camera first. One seat: the operator's terminal. About 1.25 minutes, 13 narrated lines (160 words).

## Current product

Written against the current product (ADR 0069, `docs/model-providers.md`). The plan lists this as needing credit and the owner. With the local profile (`SYNAPSE_MODEL_PROFILE=local`) the subject is `ollama-t2` and the judge `ollama-t3`, both on this Mac, so no Claude credit is spent. It needs Ollama running with the models pulled and no live call (the judge model is batch only). The front door runbook says no model needs a regate on the cloud file; the local profile is the case where one does.

## What it shows

| Chapter | On screen | Function ids |
|---|---|---|
| 1 Not yet gated | `python -m synapse.providers status` for the voice role, cut to the agent | EV5 |
| 2 Grade it again | `python -m synapse.evals.regate front_door --provider ollama-t2 --held-out X --red-team Y`: the `decision:` line, `cost` per role, `reason:` lines | EV5 |
| 3 What changed | The status line again; `git status --short prompts/ results/` | EV5 |

The spec asserts before the marker: Ollama has every profile model (`scripts/ollama_models.sh check`), the status line reads `NOT GATED FOR` first, and regate exits 0 with a `decision: promote|reject|undecided (model ...)` line. The narration reads true for any of the three decisions.

## What it does not show

- The held-out and red-team session tests on the new model. They run on Claude only today, so a person records their two results and passes them as flags. The spec refuses unless `DEMO_HELD_OUT` and `DEMO_RED_TEAM` are `pass` or `fail`; it never defaults them.
- A role refusing to start on an ungated model (`providers check --stack` needs the stack).
- A prompt that changes.

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| A `model_gates` entry in `DEMO_GATE_REPO/prompts/registry.json` and `results/evals/regate-*.json`, unless the decision is `undecided` | Until discarded | `git -C $DEMO_GATE_REPO checkout -- prompts/registry.json` |
| Local model load on this Mac (the judge is about 13 GB) | During the take | No live call may run |

## Prerequisites

- Ollama is running and `scripts/ollama_models.sh check` exits 0 (`scripts/ollama_models.sh pull` fetches what is missing).
- A throwaway worktree of main with `.venv` linked, set as `DEMO_GATE_REPO`. The spec refuses the main checkout and a dirty `prompts/`.
- `DEMO_HELD_OUT` and `DEMO_RED_TEAM` hold the two recorded results for the new model.
- Narration clips: `scripts/demo_narration.sh regate-on-another-model`.

## Owner steps

1. Choose the two flags. Run the held-out and red-team checks on the new model by hand first, or say in the take notes that the flags are stand-in values.
2. Confirm no live call or voice take is running.
3. After the take keep or discard the worktree's registry change.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/regate-on-another-model
scripts/demo_narration.sh regate-on-another-model
cd e2e && DEMO_CONFIRM=1 DEMO_REPO=$HOME/synapse-run/gate-demo DEMO_GATE_REPO=$HOME/synapse-run/gate-demo DEMO_HELD_OUT=<pass|fail> DEMO_RED_TEAM=<pass|fail> npx playwright test -c demo/playwright.config.mjs --headed demo/regate-on-another-model.spec.mjs
cd .. && node scripts/demo_narrated_mux.mjs $D demos/regate-on-another-model/regate-on-another-model-demo.mp4 --seat operator=$D/operator.webm
python3 scripts/check_demo_assets.py
# dry run offline (no command runs), from e2e/: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test ... (fixture console up: cd synapse/console/web && npm run dev:shots)
```
