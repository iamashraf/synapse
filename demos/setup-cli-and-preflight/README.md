# Setup checks and preflight

> Status: not recorded (PL11). The spec and `narration.json` are authored against the current product (2026-11-30); nothing has run against the live stack.

`synapse doctor` checks secrets and certificates, `synapse status` lists the services, and `scripts/preflight.py` drives the console and call-state on spare ports and prints PASS, NOT YET or FAIL for each step. About 1:30, 9 lines (115 words), one seat.

## Seats

| Seat | Login | On camera |
|---|---|---|
| operator | a terminal drawn as a plain page | Four command screens |

## Chapters

| Time | Chapter | Proof on screen | Function ids |
|---|---|---|---|
| tbd | Open | Title card |  |
| tbd | Doctor | `scripts/synapse doctor | head -14`: OK lines and a WARN |  |
| tbd | Status | `scripts/synapse status | head -8` |  |
| tbd | Preflight | `preflight.py ... | uniq -c` totals, then the NOT YET and FAIL lines |  |

The spec asserts every narrated claim: OK lines in doctor, `running healthy` in status, PASS counts with no FAIL, and a non-empty list of the non-PASS steps (or "none"). Each command runs off camera first; the screens show what it printed (`e2e/demo/terminal.mjs`).

## What it does not show

- `init` and `trust-ca`: both change files outside the repo.
- `seed` and `user`.

## Owner steps before each take

1. DEMO_REPO has `.venv`, `.secrets`, `.pki` and the console web build (`synapse/console/web/dist`).
2. The worktree also needs `e2e/node_modules` and `synapse/console/web/{node_modules,dist}` linked from the main checkout (browser steps FAIL without them).
   `DEMO_PREFLIGHT_REPO`: a clean linked worktree of main with `.venv` linked (`git worktree add --detach ~/synapse-run/preflight-clean main; ln -s $HOME/github_space/synapse/.venv ~/synapse-run/preflight-clean/.venv`). Preflight FAILs "repo flows/ untouched" when `git status flows/` shows any change, and the main checkout's `flows/` changes whenever a demo publishes a flow (it does today). The spec refuses otherwise.
3. Ports 18901 and 18902 free.
4. Clips made (see Reproduce).

## What a take changes

Temp folders and loopback listeners for the length of the run. Scratch file `$DEMO_OUT/setup-cli-and-preflight/scratch/preflight.txt`.

## Takes

| Run | Result |
|---|---|
| not recorded yet | |

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/setup-cli-and-preflight
scripts/demo_narration.sh setup-cli-and-preflight
cd e2e && DEMO_CONFIRM=1 DEMO_PREFLIGHT_REPO=$HOME/synapse-run/preflight-clean DEMO_REPO=$HOME/github_space/synapse perl -e 'alarm 1200; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/setup-cli-and-preflight.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/operator.webm $D/setup-cli-and-preflight-demo.mp4
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` to the main checkout's roster and `DEMO_REPO` to the main checkout (the commands need its `.venv`, `.pki` and `.secrets`). Narration clips need the live tts service, so `scripts/demo_narration.sh` runs only with the stack up.

Dry run offline against the fixture console, no live stack (every screen says "(dry run: not run)"):

```sh
cd synapse/console/web && npm run dev:shots
cd e2e && DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test -c demo/playwright.config.mjs demo/setup-cli-and-preflight.spec.mjs
```

## Before recording: UNVERIFIED

- Checked: `node --check` and eslint (recommended rules) on the spec, the narration ids against the spec, `check_demo_assets.py`, and a fixture dry run (cards, pacing, no command run).
- Not generated: the narration clips (`scripts/demo_narration.sh` needs the live tts service). The first take also checks the line lengths against the real clips.
- Never run live: the spec itself. `synapse doctor` and `status` were run by hand. `preflight.py` was run once in the main checkout (PASS lines, and the expected FAIL on a dirty `flows/`), never in a clean worktree, so the totals and NOT YET lines of the screen are unverified.
