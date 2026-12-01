# Reject a draft

> Status: authored, not recorded. The spec and narration are written against the current console. No live take and no fixture dry run has run. Times are filled in after the first accepted take.

A draft version is a candidate. The admin rejects it from the editor bar. The dialog refuses an empty reason, the admin types one, and the version becomes Rejected for good: no Publish button, and no phone number can run it. One seat, about 45 seconds, 8 narrated lines.

## What it shows

| Chapter | Seat | On screen | Function ids |
|---|---|---|---|
| 1 Reject | Admin | The editor bar of `bd03_reject`; the Reject dialog and its warning; "Say why." on an empty reason; the typed reason; the state "Rejected"; no Publish button; the version history | G4, FE4 |

The spec asserts each claim before its line: the dialog text, the refusal "Say why.", the Rejected state in the UI and by API, no Reject and no Publish button, and the reason in `flows/audit.jsonl` (checked, not narrated as a screen). The console's own Audit log keeps closed codes only, so it does not show the reason.

## What it does not show

- Publishing a version. See build-and-publish-a-flow.
- The reason on screen after the take. The console shows no reason text; the flow CLI audit does. See flow-cli.
- Binding a rejected version. The Lines dialog refuses it.

## Seats and logins

| Seat | Login | Window |
|---|---|---|
| Admin | `demo-admin-1` from `secrets/demo-roster.md` | Console `/flows` |

## Prerequisites

- The live demo stack with the console.
- `DEMO_FLOWS_DIR` points at the live stack's `flows/` folder.
- Clips made: `scripts/demo_narration.sh reject-a-draft`.

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| Seeds the throwaway flow `bd03_reject` with one candidate version by API, off camera | For good | None. The flow is bound to no phone number |
| Rejects that version | For good (a rejected version cannot be published or restored). A retake seeds a new candidate | None |
| Writes tracked files in the main checkout: `flows/registry.json`, `flows/audit.jsonl`, `flows/bd03_reject/` | Until committed or reverted | The spec copies `flows/` to `$DEMO_OUT/reject-a-draft/flows-backup` first. The owner decides what to commit |

## Owner steps

Pick a slot when no one else edits flows. Nothing else is needed.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/reject-a-draft
scripts/demo_narration.sh reject-a-draft
cd e2e && DEMO_CONFIRM=1 DEMO_FLOWS_DIR=$HOME/github_space/synapse/flows perl -e 'alarm 300; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/reject-a-draft.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/admin.webm demos/reject-a-draft/reject-a-draft-demo.mp4
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` to the main checkout's roster file and `DEMO_FLOWS_DIR` to the main checkout's `flows/`.

## Demo data

Synapse Bank is fictional. A "Demo data" tag stays on screen. The flow has no customer data.

## Chapters

| Time | Chapter |
|---|---|
| tbd | Reject |

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet |

## Before recording

- UNVERIFIED: every selector. They come from `messages.ts` (`reject`, `editor.bar.view`) and the old numbered spec (`git show 85d2e387:e2e/demo/11-flow-reject.spec.mjs`).
- UNVERIFIED: that a throwaway flow named `bd03_reject` saves through the console API on the live stack.
- UNVERIFIED: that a newly opened draft shows the Reject button for an admin.
- No fixture dry run: the fixture console has no `bd03_reject`, so the spec skips itself there.
