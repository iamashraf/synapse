# Point a line and roll back

> Status: authored, not recorded. The spec and narration are written against the current console. No live take and no fixture dry run has run. Times are filled in after the first accepted take.

A phone number runs one version of a flow. The admin moves a test-only line from version 1 to version 2 of its flow, reads the move in words, confirms, and then rolls the line back. The line serves test calls only, so no caller is affected. One seat, about 1 minute, 9 narrated lines.

## What it shows

| Chapter | Seat | On screen | Function ids |
|---|---|---|---|
| 1 Move and roll back | Admin with supervisor rights | The Phone numbers page; the row of the test line on `bd04_point v1`; the Change dialog and its sentence "will run bd04_point v2 instead of bd04_point v1"; "updated."; the row on v2; the dialog again with "This goes back to an earlier version of the same flow."; the row on v1 | G5, FE5 |

The spec asserts each claim before its line: the row's flow and version at each step (on screen and by API), both dialog sentences and both "updated." toasts. A `finally` puts the line back on v1 by API.

## What it does not show

- A public line. The take never changes a public number's binding.
- Publishing the versions. They are seeded by API. See build-and-publish-a-flow.
- Calls on the line. A call that starts keeps the version it started with.

## Seats and logins

| Seat | Login | Window |
|---|---|---|
| Admin with supervisor rights | `demo-admin-sup` from `secrets/demo-roster.md` | Console `/lines` |

## Prerequisites

- The live demo stack with the console and call-state.
- `DEMO_FLOWS_DIR` points at the live stack's `flows/` folder. Its parent must hold `.venv`: the spec runs `python -m synapse.flow bind` there once, to make the test-only line (the console cannot create a line).
- Clips made: `scripts/demo_narration.sh point-a-line-and-roll-back`.

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| Seeds `bd04_point` v1 and v2, both published (v1 retired), by API, off camera | For good | None. Only the test-only line runs it |
| Makes the test-only line `bd04_line` with no phone number, once, with the flow CLI | For good (a line can be unbound with `python -m synapse.flow unbind bd04_line`) | Optional unbind by the owner |
| Writes tracked files in the main checkout: `flows/registry.json`, `flows/entrypoints.json`, `flows/audit.jsonl`, `flows/bd04_point/` | Until committed or reverted | The spec copies `flows/` to `$DEMO_OUT/point-a-line-and-roll-back/flows-backup` first. The owner decides what to commit |

## Owner steps

Pick a slot when no one else edits flows. The line is test-only, so no public number moves. Check `writes.json` afterwards: the line must read `bd04_point v1`.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/point-a-line-and-roll-back
scripts/demo_narration.sh point-a-line-and-roll-back
cd e2e && DEMO_CONFIRM=1 DEMO_FLOWS_DIR=$HOME/github_space/synapse/flows perl -e 'alarm 420; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/point-a-line-and-roll-back.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/admin.webm demos/point-a-line-and-roll-back/point-a-line-and-roll-back-demo.mp4
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` to the main checkout's roster file and `DEMO_FLOWS_DIR` to the main checkout's `flows/`.

## Demo data

Synapse Bank is fictional. A "Demo data" tag stays on screen. The line has no phone number and no customer data.

## Chapters

| Time | Chapter |
|---|---|
| tbd | Move and roll back |

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet |

## Before recording

- UNVERIFIED: every selector. They come from `lines/messages.ts`, `flows-lib.mjs` (`changeLine`) and the old numbered spec (`git show 85d2e387:e2e/demo/12-line-bind.spec.mjs`).
- UNVERIFIED: that the console and call-state accept a line made by the CLI after start-up, and a bind to a test-only line with no number. If call-state refuses, the bind shows "Not changed" and the spec fails at the first confirm.
- UNVERIFIED: that publishing v2 retires v1 while no line is bound to it. A retake after a different ladder might refuse.
- No fixture dry run: the fixture console has no `bd04_line`, so the spec skips itself there.
