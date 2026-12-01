# Where each model runs

> Status: not recorded (PL09). The spec and `narration.json` are authored against the current product (2026-11-30); nothing has run against the live stack.

`synapse.providers status` prints every role, its model, and whether its data leaves the machine. The cloud profile says yes for every role. The local profile says no for every role and refuses any cloud entry on load. About 1:15, 9 lines (112 words), one seat.

## Seats

| Seat | Login | On camera |
|---|---|---|
| operator | a terminal drawn as a plain page | Three command screens |

## Chapters

| Time | Chapter | Proof on screen | Function ids |
|---|---|---|---|
| tbd | Open | Title card |  |
| tbd | Cloud profile | `SYNAPSE_MODEL_PROFILE=cloud ... status`: every row `data leaves machine: yes` |  |
| tbd | Local profile | the same with `local`: every row `no` |  |
| tbd | Local models | `scripts/ollama_models.sh list`: role, tag, tier, GB, installed |  |

The spec asserts every narrated claim: yes on every cloud row and no `no`; no on every local row and no `yes`; the models table with an `installed` status. Each command runs off camera first; the screens show what it printed (`e2e/demo/terminal.mjs`).

## What it does not show

- A running local stack: the profile is read, not run (`stack.sh` refuses local with mTLS, docs/local-models.md).
- Probe results, or prompts gated for the local models.
- Pulling any model.

## Owner steps before each take

1. DEMO_REPO has `.venv`. Ollama answering on 127.0.0.1:11434 for the models list.
2. Clips made (see Reproduce).

## What a take changes

Nothing.

## Takes

| Run | Result |
|---|---|
| not recorded yet | |

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/runs-on-this-machine
scripts/demo_narration.sh runs-on-this-machine
cd e2e && DEMO_CONFIRM=1 DEMO_REPO=$HOME/github_space/synapse perl -e 'alarm 300; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/runs-on-this-machine.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/operator.webm $D/runs-on-this-machine-demo.mp4
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` to the main checkout's roster and `DEMO_REPO` to the main checkout (the commands need its `.venv`, `.pki` and `.secrets`). Narration clips need the live tts service, so `scripts/demo_narration.sh` runs only with the stack up.

Dry run offline against the fixture console, no live stack (every screen says "(dry run: not run)"):

```sh
cd synapse/console/web && npm run dev:shots
cd e2e && DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test -c demo/playwright.config.mjs demo/runs-on-this-machine.spec.mjs
```

## Before recording: UNVERIFIED

- Checked: `node --check` and eslint (recommended rules) on the spec, the narration ids against the spec, `check_demo_assets.py`, and a fixture dry run (cards, pacing, no command run).
- Not generated: the narration clips (`scripts/demo_narration.sh` needs the live tts service). The first take also checks the line lengths against the real clips.
- Never run live: the spec itself. Both status commands and the models list were run by hand; the output matches the spec checks. The local profile was only read.
