# two-flow-engines: the same calls on direct and langgraph

> Status: not recorded. Authored 2026-11-30 and never run: no live take, no fixture dry run. The spec and the narration are written against the current product. Times are filled in after the first accepted take.

A call can run on the `direct` or the `langgraph` flow engine. Five scripted calls run live on each, and a report compares flow steps, tool calls and reply delay. Each screen is one real command and its real output, drawn on a plain page (the pattern of [prompt-promotion-gate](../prompt-promotion-gate/README.md)). Not a live terminal. The spec runs every command off camera first. One seat: the operator's terminal. About 1.25 minutes, 12 narrated lines (146 words).

## Current product

Written against the current product (`e2e/parity-live.mjs`; `e2e/README.md`, "Engine parity run"). The two live passes are owner steps before the spec. The second needs the `agent` service recreated with `FLOW_ENGINE=langgraph`, which touches the stack, so the spec only reads the two result files and runs free commands.

## What it shows

| Chapter | On screen | Function ids |
|---|---|---|
| 1 Offline first | `pytest -q` on the parity, conformance and langgraph engine tests; the summary line | AG5 |
| 2 The same five calls | One line per scenario from `results/parity/direct.json` and `langgraph.json`: flow steps and tool calls, side by side | AG5 |
| 3 The parity report | `node e2e/parity-live.mjs --report ...`: `Overall`, one row per scenario, `Reply delay` | AG5 |

The spec refuses unless both files are complete live runs for their own engine (not a dry run, not aborted). It asserts the offline tests pass, five scenarios print, and the report names `Overall: **pass**` or `**fail**`. The narration names no result: a mismatch can be model variance.

## What it does not show

- Switching the engine on the stack.
- A caller cutting in mid-sentence, or the error path (not scripted live; covered offline).
- A fix for a mismatch.

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| Owner passes: 10 live calls, about 2 USD of Claude requests, and `agent` recreated once (additive only) | Spent | Put `FLOW_ENGINE` back to `direct` |
| The spec writes `results/parity/report-<time>.md` in `DEMO_REPO` (untracked) | Until deleted | `rm results/parity/report-*.md` |

## Cost

The spec itself spends nothing. The two owner passes make live Claude requests: 5 scripted calls per engine, 11 spoken turns per pass.

| Step | Requests and tokens | Cost |
|---|---|---|
| Direct pass, 5 calls | 11 spoken turns | part of the 2 USD cap |
| Langgraph pass, 5 calls | 11 spoken turns; the guard reads the direct pass spend and stops before the cap | part of the 2 USD cap |
| The spec: offline tests and `--report` | none | $0 |

## Prerequisites

- Both result files exist and are live runs: `results/parity/direct.json` and `results/parity/langgraph.json` (Owner steps).
- Narration clips: `scripts/demo_narration.sh two-flow-engines`.

## Owner steps

1. Run the direct pass: `node e2e/parity-live.mjs --engine direct --live` (stack up with `scripts/stack.sh up --test`, host `ant` login valid, load1 at most 4, no other live run).
2. Recreate `agent` with `FLOW_ENGINE=langgraph` (additive: never down or prune the shared podman), then run `node e2e/parity-live.mjs --engine langgraph --live`.
3. Put `FLOW_ENGINE` back to `direct`. Book the spend (cap 2 USD for both passes).

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/two-flow-engines
scripts/demo_narration.sh two-flow-engines
cd e2e && DEMO_CONFIRM=1 DEMO_REPO=$HOME/github_space/synapse npx playwright test -c demo/playwright.config.mjs --headed demo/two-flow-engines.spec.mjs
cd .. && node scripts/demo_narrated_mux.mjs $D demos/two-flow-engines/two-flow-engines-demo.mp4 --seat operator=$D/operator.webm
python3 scripts/check_demo_assets.py
# dry run offline (no command runs), from e2e/: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test ... (fixture console up: cd synapse/console/web && npm run dev:shots)
```
