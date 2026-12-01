# Re-mask old stored text

> Status: not recorded (PL08). The spec and `narration.json` are authored against the current product (2026-11-30); nothing has run against the live stack.

Text stored before a masking fix can hold a short PIN in clear. `remask_stored.py` masks it again: a dry run counts, apply writes a backup first, and a second run changes nothing. The demo runs it on scratch copies of the two stores. About 1:30, 13 lines (141 words), one seat.

## Seats

| Seat | Login | On camera |
|---|---|---|
| operator | a terminal drawn as a plain page | Five command screens |

## Chapters

| Time | Chapter | Proof on screen | Function ids |
|---|---|---|---|
| tbd | Open | Title card |  |
| tbd | Before | `sqlite3 memory.db "select text from checkpoints"` reads `my pin is 482` | F2 |
| tbd | Dry run | `rows_changed: 4`, counts only |  |
| tbd | Apply | `--apply --backup-dir backup` with `CALLSTATE_PORT=18800 MEMORY_PORT=18801`: `rows_changed: 4` |  |
| tbd | After and again | `my pin is [number withheld]`; a second apply: `rows_changed: 0` |  |

The spec asserts every narrated claim: the clear PIN before, `rows_changed` 4, 4 and 0 for the dry run, the first apply and the second apply, and the masked text after. Each command runs off camera first; the screens show what it printed (`e2e/demo/terminal.mjs`).

## What it does not show

- The real stores: they are never read or written. Owner decision for a real run: stop call-state and memory first (the script refuses while they answer).
- The `escalations.attachment` field the script does not rewrite.
- Deleting the backups.

## Owner steps before each take

1. DEMO_REPO has `.venv`.
2. `sqlite3` on the PATH.
3. Clips made (see Reproduce).

## What a take changes

Only `$DEMO_OUT/re-mask-old-text/scratch/` (two scratch databases and two backup folders; the backups hold the made-up clear text).

## Takes

| Run | Result |
|---|---|
| not recorded yet | |

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/re-mask-old-text
scripts/demo_narration.sh re-mask-old-text
cd e2e && DEMO_CONFIRM=1 DEMO_REPO=$HOME/github_space/synapse perl -e 'alarm 600; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/re-mask-old-text.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/operator.webm $D/re-mask-old-text-demo.mp4
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` to the main checkout's roster and `DEMO_REPO` to the main checkout (the commands need its `.venv`, `.pki` and `.secrets`). Narration clips need the live tts service, so `scripts/demo_narration.sh` runs only with the stack up.

Dry run offline against the fixture console, no live stack (every screen says "(dry run: not run)"):

```sh
cd synapse/console/web && npm run dev:shots
cd e2e && DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test -c demo/playwright.config.mjs demo/re-mask-old-text.spec.mjs
```

## Before recording: UNVERIFIED

- Checked: `node --check` and eslint (recommended rules) on the spec, the narration ids against the spec, `check_demo_assets.py`, and a fixture dry run (cards, pacing, no command run).
- Not generated: the narration clips (`scripts/demo_narration.sh` needs the live tts service). The first take also checks the line lengths against the real clips.
- Never run live: the spec itself. The scratch stores, the dry run, both applies and the masked text were run by hand: 4, 4, 0 rows, `my pin is [number withheld]`.
