# Flow steps

> Status: authored, not recorded. The spec and narration are written against the current console. No live take and no fixture dry run has run. Times are filled in after the first accepted take.

The admin walks a lost-card flow in the editor: an AI step with the knowledge search, a confirm step that guards a card freeze, the action behind it, and a hand to a person. The live check refuses a route that reaches the action without a confirmed yes, and the publish gate walks every route. One seat, about 1.5 minutes, 10 narrated lines. No model call and no customer.

## What it shows

| Chapter | Seat | On screen | Function ids |
|---|---|---|---|
| 1 The steps | Admin | The canvas of `bd05_steps`; the AI step's Tools checklist with the knowledge search; the confirm step's Action `request_freeze`; its yes edge to the action; the action `freeze_card` | G2, FE15, CU12 |
| 2 The guard | Admin | A timeout edge moved to the action; the live check's issue "changes state and is reachable without a confirmed yes"; Save off; Undo; "No problems" | G2, FE15 |
| 3 The gate | Admin | The hand-to-a-person step with queue general; Publish; the gate's "Every route can be walked" passed | G2, G4 |

The spec asserts each claim before its line: the Tools group and its knowledge entry, the confirm's action value, the yes connection, the refusal text with Save off (aria-disabled), a clean check after Undo, the queue value, and the gate's checks (no "Failed", the walk passed, and the flow's active version is the seeded one).

## What it does not show

- A test call per step. The plan asked for one. A call through the confirm step would freeze a demo card, and one through the hand to a person needs a person at a desk. Those are shown in freeze-a-card-in-chat and a-person-takes-over.
- Building the steps. The flow is seeded; the take reads and tests it. See build-and-publish-a-flow for adding a step.
- Binding the flow to a phone number.

## Seats and logins

| Seat | Login | Window |
|---|---|---|
| Admin | `demo-admin-1` from `secrets/demo-roster.md` | Console `/flows` |

## Prerequisites

- The live demo stack with the console.
- `DEMO_FLOWS_DIR` points at the live stack's `flows/` folder.
- Clips made: `scripts/demo_narration.sh flow-steps`.

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| Seeds `bd05_steps`, a copy of the lost-card starter, as a candidate by API, off camera | For good | None. The flow is bound to no phone number |
| Publishes that version from the editor bar | For good (versions are never deleted). A retake seeds a new candidate | None |
| Writes tracked files in the main checkout: `flows/registry.json`, `flows/audit.jsonl`, `flows/bd05_steps/` | Until committed or reverted | The spec copies `flows/` to `$DEMO_OUT/flow-steps/flows-backup` first. The owner decides what to commit |

## Owner steps

Pick a slot when no one else edits flows. Nothing else is needed.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/flow-steps
scripts/demo_narration.sh flow-steps
cd e2e && DEMO_CONFIRM=1 DEMO_FLOWS_DIR=$HOME/github_space/synapse/flows perl -e 'alarm 600; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/flow-steps.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/admin.webm demos/flow-steps/flow-steps-demo.mp4
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` to the main checkout's roster file and `DEMO_FLOWS_DIR` to the main checkout's `flows/`.

## Demo data

Synapse Bank is fictional. A "Demo data" tag stays on screen. The flow has no customer data.

## Chapters

| Time | Chapter |
|---|---|
| tbd | The steps |
| tbd | The guard |
| tbd | The gate |

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet |

## Before recording

- UNVERIFIED: every selector. They come from `messages.ts`, `flows-lib.mjs` and the old numbered specs (`git show 85d2e387:e2e/demo/05-flow-knowledge.spec.mjs`, `06-flow-confirm.spec.mjs`, `07-flow-escalate.spec.mjs`).
- UNVERIFIED: that the seeded graph (`flows-graph.mjs` `STARTER`, renamed) passes the publish gate on the live stack. It validates by API in the older demos, but no take has published it. A gate refusal fails the take at the publish step.
- UNVERIFIED: that the knowledge tool's label contains "knowledge".
- No fixture dry run: the fixture console has no `bd05_steps`, so the spec skips itself there.
