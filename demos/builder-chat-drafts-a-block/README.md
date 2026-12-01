# Builder chat drafts a block

> Status: authored, not recorded. The spec and narration are written against the current console. No live take and no fixture dry run has run. Times are filled in after the first accepted take.

The Builder chat also drafts blocks. The admin asks for a stricter guardrail and saves it as a draft. Then the admin asks for a guardrail looser than the safety floor. The validator marks it Not valid, gives the reason and offers no Save button. One narrated seat, about 3 minutes, 11 narrated lines.

## What it shows

| Chapter | Seat | On screen | Function ids |
|---|---|---|---|
| 1 A valid block | Admin | A guardrail proposal; its changes from fixed tables; Save as draft | AS1, AS2 |
| 2 A refused block | Admin | A looser guardrail proposal; Not valid; Why this is not valid; no Save button | AS3 |

The spec asserts the proposal cards by name, the status text, the draft toast, the Not valid state with its reason, and that Save as draft is absent on the invalid card.

## What it does not show

- Promoting the draft. The gate and promotion are shown in build-and-publish-a-flow.
- The assistant's wording. It is model output and differs per take; the spec checks the cards and their status only.
- Other block kinds (policy, template, agent). They use the same card; the guardrail is the one with a floor to break.

## Seats and logins

| Seat | Login | Window |
|---|---|---|
| Admin | `demo-admin-1` from `secrets/demo-roster.md` | Console `/builder` |

## Prerequisites

- The live demo stack with the console and the studio assistant: `scripts/stack.sh studio` and the ant login (`deploy/compose.studio-ant-login.yaml`). Without it the first request fails and the spec stops.
- Model credit for the assistant turns. Book it in the demo spend ledger.
- Clips made: `scripts/demo_narration.sh builder-chat-drafts-a-block`.

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| Two chat messages and their proposals | For good | None |
| One draft guardrail `bd13_strict_<suffix>` | For good (no delete) | None. Nothing is published or promoted |
| The invalid proposal stays in the chat only | For good | None |

## Owner steps

Before the take: start the studio profile and the ant login, and book the credit. After the take: nothing.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/builder-chat-drafts-a-block
scripts/demo_narration.sh builder-chat-drafts-a-block
cd e2e && DEMO_CONFIRM=1 DEMO_CREDIT_CONFIRM=1 perl -e 'alarm 720; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/builder-chat-drafts-a-block.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/admin.webm demos/builder-chat-drafts-a-block/builder-chat-drafts-a-block-demo.mp4
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` to the main checkout's roster file. No fixture dry run: the spec needs the real assistant, so it does not skip in fixtures but is untested there.

## Demo data

Synapse Bank is fictional. A "Demo data" tag stays on screen. No customer data is used.

## Chapters

| Time | Chapter |
|---|---|
| tbd | A valid block |
| tbd | A refused block |

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet |

## Before recording

- UNVERIFIED: every selector. They come from `features/builder` and `studio/blocks/guardrail.py`; no old spec drove it.
- UNVERIFIED: that the assistant PROPOSES the loose guardrail instead of declining in words. If it declines, the spec fails at the second card; retake or reword the request.
- UNVERIFIED: the text "Why this is not valid" on an invalid card.
- UNVERIFIED: that a proposal can be answered while the first card is still on screen (the second ask reuses the same chat).
- Waits for the assistant can run 1 to 3 minutes of still screen. Check in review (`check_demo_gaps.mjs`).
