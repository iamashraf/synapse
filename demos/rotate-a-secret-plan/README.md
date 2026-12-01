# Rotate a secret: the plan

> Status: not recorded (PL12). The spec and `narration.json` are authored against the current product (2026-11-30); nothing has run against the live stack.

`synapse rotate` prints a plan first. It names the class, what changes and which services it recreates, ends with "nothing changed; re-run with --yes to apply", and writes nothing without `--yes`. A file count proves it. About 1:15, 9 lines (111 words), one seat.

## Seats

| Seat | Login | On camera |
|---|---|---|
| operator | a terminal drawn as a plain page | Three command screens |

## Chapters

| Time | Chapter | Proof on screen | Function ids |
|---|---|---|---|
| tbd | Open | Title card |  |
| tbd | List | `rotate --list | head -8`: class, safety, consumers |  |
| tbd | Plan | `STACK_DEMO=1 STACK_MTLS=1 scripts/synapse rotate staff-token` |  |
| tbd | Proof | `find .secrets -type f -mmin -2 | wc -l` is 0 |  |

The spec asserts every narrated claim: a `staff-token  roll-safe` row, the plan text ending "nothing changed; re-run with --yes to apply", and a count of 0. Each command runs off camera first; the screens show what it printed (`e2e/demo/terminal.mjs`).

## What it does not show

- `--yes` is never run, on or off camera.
- Rotating a CA or leaf (`rotate leaf`).

## Owner steps before each take

1. DEMO_REPO has `.venv` and `.secrets`.
2. UNVERIFIED: the plan screen was read from `synapse/setup/rotate.py` (`_plan`), not run. The authoring session was not allowed to run it. Check the first take.
3. Clips made (see Reproduce).

## What a take changes

Nothing: plan only.

## Takes

| Run | Result |
|---|---|
| not recorded yet | |

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/rotate-a-secret-plan
scripts/demo_narration.sh rotate-a-secret-plan
cd e2e && DEMO_CONFIRM=1 DEMO_REPO=$HOME/github_space/synapse perl -e 'alarm 420; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/rotate-a-secret-plan.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/operator.webm $D/rotate-a-secret-plan-demo.mp4
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` to the main checkout's roster and `DEMO_REPO` to the main checkout (the commands need its `.venv`, `.pki` and `.secrets`). Narration clips need the live tts service, so `scripts/demo_narration.sh` runs only with the stack up.

Dry run offline against the fixture console, no live stack (every screen says "(dry run: not run)"):

```sh
cd synapse/console/web && npm run dev:shots
cd e2e && DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test -c demo/playwright.config.mjs demo/rotate-a-secret-plan.spec.mjs
```

## Before recording: UNVERIFIED

- Checked: `node --check` and eslint (recommended rules) on the spec, the narration ids against the spec, `check_demo_assets.py`, and a fixture dry run (cards, pacing, no command run).
- Not generated: the narration clips (`scripts/demo_narration.sh` needs the live tts service). The first take also checks the line lengths against the real clips.
- Never run live: the spec itself. `rotate --list` was run by hand. The `rotate staff-token` plan was NOT run (the authoring session was denied); its text is read from `synapse/setup/rotate.py`.
