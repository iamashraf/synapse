# Verify a signed log offline

> Status: not recorded (PL07). The spec and `narration.json` are authored against the current product (2026-11-30); nothing has run against the live stack.

A signed audit log is checked on a machine that runs nothing else, with only the log and its key folder. One changed word on a copy breaks the check, and the check names the file, line and row. About 1:00, 9 lines (119 words), one seat.

## Seats

| Seat | Login | On camera |
|---|---|---|
| operator | a terminal drawn as a plain page | Four real command screens |

## Chapters

| Time | Chapter | Proof on screen | Function ids |
|---|---|---|---|
| tbd | Open | Title card |  |
| tbd | Files | `ls machine-b/log machine-b/keys` | one segment, `chain.head`, one key |
| tbd | Verify | `audit_verify.py verify ...` prints `ok rows=9 segments=1`, exit 0 | F9 |
| tbd | Tamper and verify | a `perl` one-liner flips one word on a copy; verify prints `broken mac audit-000001.jsonl:2 seq=1`, exit 1 | F9 |

The spec asserts every narrated claim: the file names, `ok rows=9 segments=1` with exit 0, that the tampered copy differs, and `broken mac ...` with exit 1. Each command runs off camera first; the screens show what it printed (`e2e/demo/terminal.mjs`).

## What it does not show

- The live service logs: the demo writes its own made-up log with the services' writer (`e2e/demo/pl_scratch.py audit`).
- Who made a row: the check proves the chain, not the author.
- The in-console Verify chain button (see prove-the-record).

## Owner steps before each take

1. DEMO_REPO has `.venv` (a worktree has none: set `DEMO_REPO` to the main checkout).
2. Clips made (see Reproduce).

## What a take changes

Only `$DEMO_OUT/verify-the-log-offline/scratch/`. No container, no stack file.

## Takes

| Run | Result |
|---|---|
| not recorded yet | |

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/verify-the-log-offline
scripts/demo_narration.sh verify-the-log-offline
cd e2e && DEMO_CONFIRM=1 DEMO_REPO=$HOME/github_space/synapse perl -e 'alarm 600; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/verify-the-log-offline.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/operator.webm $D/verify-the-log-offline-demo.mp4
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` to the main checkout's roster and `DEMO_REPO` to the main checkout (the commands need its `.venv`, `.pki` and `.secrets`). Narration clips need the live tts service, so `scripts/demo_narration.sh` runs only with the stack up.

Dry run offline against the fixture console, no live stack (every screen says "(dry run: not run)"):

```sh
cd synapse/console/web && npm run dev:shots
cd e2e && DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test -c demo/playwright.config.mjs demo/verify-the-log-offline.spec.mjs
```

## Before recording: UNVERIFIED

- Checked: `node --check` and eslint (recommended rules) on the spec, the narration ids against the spec, `check_demo_assets.py`, and a fixture dry run (cards, pacing, no command run).
- Not generated: the narration clips (`scripts/demo_narration.sh` needs the live tts service). The first take also checks the line lengths against the real clips.
- Never run live: the spec itself. The scratch log, both verify runs and the tamper were run by hand with the repo `.venv`: `ok rows=9 segments=1` exit 0, then `broken mac audit-000001.jsonl:2 seq=1` exit 1.
