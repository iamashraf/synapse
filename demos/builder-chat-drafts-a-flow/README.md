# Builder chat drafts a flow

> Status: authored, not recorded. The spec and narration are written against the current console. No live take and no fixture dry run has run. Times are filled in after the first accepted take.

In the flow workspace (`/builder/flows/<name>`: the canvas beside the builder chat) the admin describes a new flow in words. The assistant proposes it as a change. Only the admin's click saves it, and only as a draft: the canvas then redraws from it. Submit is shown, not pressed. One narrated seat, about 2 minutes, 11 narrated lines.

## What it shows

| Chapter | Seat | On screen | Function ids |
|---|---|---|---|
| 1 Ask | Admin | The workspace of a flow with no draft: "No draft yet" on the canvas, the chat beside it; Start chat; the request typed | AS1, AS2 |
| 2 Proposal | Admin | Under Proposals, the card "Proposed change to <name>" with its list of changes and the Save as draft button | AS1, FE15 |
| 3 Draft | Admin | Save as draft; the canvas redraws and the label reads "Draft rev N"; the card moves under "Saved (1)"; the Submit button, not pressed | AS1, AS2 |

The spec asserts structure before each line: the proposal card with the flow name, the assistant job Done, the draft toast, the draft over the API, the "Draft rev N" label, "Saved (1)" and the Submit button. It never checks the assistant's words. The workspace card has no status label, so the narration does not read one.

## What it does not show

- Submit, the gate and promotion. Submit is only pointed at. The gate and promotion are shown in build-and-publish-a-flow.
- Review draft and Open in Workflows. The workspace card does not have them; the old Builder chat (`/builder`) does.
- The assistant's wording. It is model output and differs per take; the spec checks the cards and their status only.
- Chat with a person or a caller. This is staff only.

## Seats and logins

| Seat | Login | Window |
|---|---|---|
| Admin | `demo-admin-1` from `secrets/demo-roster.md` | Console `/builder/flows/<name>` (opened by address, off camera) |

## Prerequisites

- The live demo stack with the console and the studio assistant: `scripts/stack.sh studio` and the ant login (`deploy/compose.studio-ant-login.yaml`). Without it the first request fails and the spec stops.
- Model credit for the assistant turns. Book it in the demo spend ledger.
- Clips made: `scripts/demo_narration.sh builder-chat-drafts-a-flow`.

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| One empty chat session from the off-camera check, and the take's chat | For good | None |
| One draft of `bd_hours_<letters>` in the studio store | For good (no delete) | None. Nothing is published, promoted or bound |
| Audit rows for the chat and the save | For good | None |

## Owner steps

Before the take: start the studio profile and the ant login, and book the credit. After the take: nothing.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/builder-chat-drafts-a-flow
scripts/demo_narration.sh builder-chat-drafts-a-flow
cd e2e && DEMO_CONFIRM=1 DEMO_CREDIT_CONFIRM=1 perl -e 'alarm 720; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/builder-chat-drafts-a-flow.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/admin.webm demos/builder-chat-drafts-a-flow/builder-chat-drafts-a-flow-demo.mp4
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` to the main checkout's roster file. No fixture dry run: the spec needs the real assistant, so it does not skip in fixtures but is untested there.

## Demo data

Synapse Bank is fictional. A "Demo data" tag stays on screen. No customer data is used.

## Chapters

| Time | Chapter |
|---|---|
| tbd | Ask |
| tbd | Proposal |
| tbd | Draft |

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet |

## Before recording

- UNVERIFIED: every selector. They come from `features/builder/workspace` and its vitest cases and the live shots in `~/synapse-run/shots/workspace/`; no live spec has driven the workspace.
- UNVERIFIED: that the assistant proposes a flow with the requested name from this prompt. If it asks a question instead, the spec fails at the proposal card; retake.
- UNVERIFIED: that a name with no draft opens the workspace on "No draft yet" with a Start chat button, and that the canvas shows the draft within 30 seconds of Save (the page polls every 3 seconds).
- A narrated claim: the Draft label. The page makes no "not live" claim of its own; only the toast after Save says the draft "is not a flow yet".
- Waits for the assistant can run 1 to 3 minutes of still screen. The wait line covers the first part. Check in review (`check_demo_gaps.mjs`).
