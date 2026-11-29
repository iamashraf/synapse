# Freeze a card in chat

> Status: not recorded. The spec and narration are written; no live take or fixture dry run has run. Times are filled in after the first accepted take.

A verified customer freezes a lost card in chat. Code checks the yes before anything changes, and the supervisor sees every action and refusal on the call page. Two seats, about 2.5 minutes, 25 narrated lines (241 words).

## What it shows

| Chapter | Seat | On screen | Function ids |
|---|---|---|---|
| Open | Customer | Title card; status "Not yet verified" | CU2 |
| 1 Prove who you are | Customer | Topic "Lost or stolen card"; the "Verification progress" checklist; Customer ID and Date of birth typed in a private field (dots); the chat shows "[customer ID withheld]" and "[date of birth withheld]"; the Demo phone panel (code blurred); status "We have confirmed it is you" | CU2, CU3, CU4, PG2 |
| 2 Freeze the card | Customer | The read-back question with the card number as "[number withheld]"; "Yes, freeze it."; the reply "frozen"; End chat | CU5, PG2 |
| 3 Supervisor view | Supervisor | Live wall, filter Ended; the chat's row; Verification "strong_verified"; Account actions: "Freeze read back", "Caller confirmed the freeze", "Card frozen", each Done; Refused attempts: either none, or one "Hand-off to a specialist" row; a withheld transcript turn | SV1, SV2, SV3, AG4, PG4, PG2 |

The spec asserts every narrated claim before its line: status texts, checklist items, the password field, the withheld chat messages, the blurred code, the read-back's question mark and withheld card number, "frozen", the wall row, the tier, the three Done action rows, the refusal rows, and a masked transcript without the persona's ID or date of birth. Checks after the freeze are soft, so a late miss still finishes the take.

## What it does not show

- An unfreeze. The bank has none.
- The card number or its last four. Both stay withheld on every screen.
- A voice call, the PIN keypad or a wrong date of birth.
- A person taking the chat.
- Live card status. The Account actions footer says "Not a live card status."

## Seats and logins

| Seat | Login (from `secrets/demo-roster.md`) | Window |
|---|---|---|
| Customer | None. Persona Dee Demo (C2004) from `.secrets/demo/seed-callers.env` (`DEMO_PERSONA` overrides) | Customer page |
| Supervisor | The supervisor login | Console `/wall` |

Dee Demo is a fresh caller with one debit card. She is used, not Ana Demo (C2001), so C2001's voiceprint stays clean for the call demos, and no erase or reseed is needed before the take.

## Prerequisites

- The live demo stack with the demo customer page (`STACK_DEMO=1`, for the Demo phone panel) and `SYNAPSE_CHAT_VERIFY=1`.
- The Main line on a `main_line` version with a `freeze_confirm` step.
- Dee Demo exists in the bank with an active debit card (below).
- Clips made: `scripts/demo_narration.sh freeze-a-card-in-chat`.
- Nobody else ends a chat or call while the take runs. The spec opens the newest ended wall row and fails unless its transcript holds "I lost my debit card."

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| Dee Demo's debit card frozen (one-way) | For good (the bank has no unfreeze) | Only an erase of C2004 to C2006 and `demo_reseed.sh all` (new credentials for all six) |
| One verified chat, with its call record and model calls | For good | None |
| A memory record of the verified chat | 90 days | Erase C2004 on `/admin/privacy` |

## Owner steps

Before the take:

1. Check that the fresh callers exist: `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh add-callers` from the main checkout ([details](../reseed-demo-callers.md#fresh-callers-c2004-to-c2006)). A second run is a no-op.
2. Check that no earlier take or rehearsal has called as Dee Demo. One take uses her card up.

Retake: the one spare in a cycle is Cy Demo (C2003). Erase C2001 to C2003 on `/admin/privacy`, run `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh`, then run the spec with `DEMO_PERSONA='Cy Demo'`. CX02 shares this spare.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/freeze-a-card-in-chat
scripts/demo_narration.sh freeze-a-card-in-chat
cd e2e && DEMO_CONFIRM=1 perl -e 'alarm 720; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/freeze-a-card-in-chat.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D demos/freeze-a-card-in-chat/freeze-a-card-in-chat-demo.mp4 \
  --seat customer=$D/customer.webm --seat supervisor=$D/supervisor.webm
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_CALLERS` and `DEMO_ROSTER` to the main checkout's files.

Dry run offline: start the fixture console (`cd synapse/console/web && npm run dev:shots`), then run the spec from `e2e/` with `DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174`. It runs chapter 3 only, on a fixture call, and never opens the customer page.

## Demo data

Synapse Bank and its customers are fictional. A "Demo data" tag stays on screen. The persona's values come from the seeded callers file at run time and are typed into password fields. The one-time code is blurred from the first frame it enters the page. Call and trace ids on the console are cut to dots plus their last 4 characters.

## Chapters

| Time | Chapter |
|---|---|
| tbd | Prove who you are |
| tbd | Freeze the card |
| tbd | Supervisor view |

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet |

## Before recording

- UNVERIFIED: Dee Demo (C2004) exists in the live bank. `add-callers` has not been confirmed to have run (it needs podman).
- UNVERIFIED: the Main line's live version. The repo's `flows/entrypoints.json` says `main_line` v004; the guides say v005. The spec needs a version with a `freeze_confirm` step.
- The selectors come from j1's one live take (`git show 85d2e387:demos/j1-lost-card-chat/README.md`). This spec reorders and cuts that script, so its pacing and the gap check are untested.
- The refused hand-off appeared on every lost-card chat in j1. The spec handles both cases with two lines (`sup-refused`, `sup-refusals`).
- The read-back's wording comes from code (`CHAT.readback`, "I'll freeze your debit card ending ... Shall I go ahead?"). The spec matches a question about the freeze and "[number withheld]".
- There is no stop-before-yes switch. Rehearse the pacing on the fixture console, or on the spare caller.
