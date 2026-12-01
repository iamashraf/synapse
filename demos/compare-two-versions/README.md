# Compare two versions

> Status: authored, not recorded. The spec and narration are written against the current console. No live take and no fixture dry run has run. Times are filled in after the first accepted take.

The admin opens the newest version of a flow and reads what changed, first against the version before it, then against the first version. Each change is a card that finds its step on the canvas. Nothing is saved or published. One seat, about 45 seconds, 7 narrated lines.

## What it shows

| Chapter | Seat | On screen | Function ids |
|---|---|---|---|
| 1 Compare | Admin | The Flows page; the version history of `bd02_compare`; the Changes view; "Compare with"; the summary "1 changed", then "1 step added, 1 changed, 1 connection added, 1 connection removed"; a change card for the added step; the canvas | G3, FE3 |

The spec asserts each claim before its line: the history table, the Changes tab, the heading "Changes from vN to vM", both summaries, and a card for the added step `human`.

## What it does not show

- Publishing or rejecting from the Changes view. See build-and-publish-a-flow and reject-a-draft.
- Rolling back to an older version. See point-a-line-and-roll-back.
- A conflict between two admins' saves.

## Seats and logins

| Seat | Login | Window |
|---|---|---|
| Admin | `demo-admin-1` from `secrets/demo-roster.md` | Console `/flows` |

## Prerequisites

- The live demo stack with the console.
- `DEMO_FLOWS_DIR` points at the live stack's `flows/` folder (the console writes the main checkout, not a worktree).
- Clips made: `scripts/demo_narration.sh compare-two-versions`.

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| Seeds the throwaway flow `bd02_compare` with three drafts (v001 to v003) by API, off camera, only when its newest three versions are not already these | For good (versions are never deleted) | None. The flow is bound to no phone number |
| Writes tracked files in the main checkout: `flows/registry.json`, `flows/audit.jsonl`, `flows/bd02_compare/` | Until committed or reverted | The spec copies `flows/` to `$DEMO_OUT/compare-two-versions/flows-backup` first. The owner decides what to commit |

## Owner steps

Pick a slot when no one else edits flows. The seed is the only write. A retake writes nothing more.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/compare-two-versions
scripts/demo_narration.sh compare-two-versions
cd e2e && DEMO_CONFIRM=1 DEMO_FLOWS_DIR=$HOME/github_space/synapse/flows perl -e 'alarm 300; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/compare-two-versions.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/admin.webm demos/compare-two-versions/compare-two-versions-demo.mp4
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` to the main checkout's roster file and `DEMO_FLOWS_DIR` to the main checkout's `flows/`.

## Demo data

Synapse Bank is fictional. A "Demo data" tag stays on screen. The flow has no customer data.

## Chapters

| Time | Chapter |
|---|---|
| tbd | Compare |

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet |

## Before recording

- UNVERIFIED: every selector. They come from `ChangeList.tsx`, `FlowEditorScreen.tsx` and the old numbered spec (`git show 85d2e387:e2e/demo/09-flow-diff.spec.mjs`).
- UNVERIFIED: that a throwaway flow named `bd02_compare` saves through the console API on the live stack (the same call build-and-publish-a-flow uses for its seed).
- UNVERIFIED: the flow editor opens in the Editor view and the Changes tab compares with the version before by default.
- No fixture dry run: the fixture console has no `bd02_compare`, so the spec skips itself there.
