# Freeze a card in chat

> Status: recorded 2026-12-04 (2:16).

A verified customer freezes a lost card in chat. Code checks the yes before anything changes, and the supervisor sees every action and refusal on the call page. Two seats, about 2 and a quarter minutes, 27 narrated lines (278 words).

## What it shows

| Chapter | Seat | On screen | Function ids |
|---|---|---|---|
| Open | Customer | Title card; status "Not yet verified" | CU2 |
| 1 Prove who you are | Customer | Topic "Lost or stolen card"; the "Verification progress" checklist; Customer ID and Date of birth typed in a private field (dots); the chat shows "[customer ID withheld]" and "[date of birth withheld]"; the Demo phone panel (code blurred); status "We have confirmed it is you" | CU2, CU3, CU4, PG2 |
| 2 Freeze the card | Customer | The hand-off reply (the assistant may first ask in its own words, and the customer says "Yes, please."); the read-back question with the card number as "[number withheld]"; "Yes, freeze it."; the reply "frozen"; End chat | CU5, PG2 |
| 3 Supervisor view | Supervisor | Live wall, filter Ended; the chat's row; Verification "Verified"; Account actions: "Freeze read back", "Caller confirmed the freeze", "Card frozen", each Done; Refused attempts: either none, or one "Hand-off to a specialist" row; a withheld transcript turn | SV1, SV2, SV3, AG4, PG4, PG2 |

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
| Customer | None. A throwaway customer from `.secrets/demo/seed-callers.env`, named in `DEMO_PERSONA` | Customer page |
| Supervisor | The supervisor login | Console `/wall` |

The take freezes the customer's one debit card, so it uses a throwaway customer and removes it afterwards. No erase or reseed is needed.

## Prerequisites

- The live demo stack with the demo customer page (`STACK_DEMO=1`, for the Demo phone panel) and `SYNAPSE_CHAT_VERIFY=1`.
- The Main line on a `main_line` version with a `freeze_confirm` step.
- A throwaway customer exists (below).
- Clips made: `scripts/demo_narration.sh freeze-a-card-in-chat`.
- Nobody else ends a chat or call while the take runs. The spec opens the newest ended wall row and fails unless its transcript holds "I lost my debit card."

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| The customer's debit card frozen (the bank has no unfreeze) | Until the customer is removed | `demo_customer.sh remove` |
| One verified chat, its call record and its memory | Until the customer is removed | `demo_customer.sh remove` |
| Audit rows and traces of the take | For good | None |

## Owner steps

From the main checkout ([details](../reseed-demo-callers.md#throwaway-customers)):

1. Before the take: `DEMO_CUSTOMER_CONFIRM=1 scripts/demo_customer.sh add "Lena Demo"` and note the id.
2. After the take is checked: `DEMO_CUSTOMER_CONFIRM=1 scripts/demo_customer.sh remove <id>`.

A retake needs a new customer.

## Reproduce

```sh
export DEMO_OUT=$PWD/results/demo-out D=$PWD/results/demo-out/freeze-a-card-in-chat
scripts/demo_narration.sh freeze-a-card-in-chat
cd e2e && DEMO_CONFIRM=1 DEMO_PERSONA='Lena Demo' perl -e 'alarm 720; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/freeze-a-card-in-chat.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D   # fails on an unnarrated or late change, or a clipped chat
node scripts/demo_narrated_mux.mjs $D $D/freeze-a-card-in-chat-demo.mp4 \
  --seat customer=$D/customer.webm --seat supervisor=$D/supervisor.webm
node demos/player/review/stage.ts freeze-a-card-in-chat $D/freeze-a-card-in-chat-demo.mp4
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_CALLERS` and `DEMO_ROSTER` to the main checkout's files.

Dry run offline: start the fixture console (`cd synapse/console/web && npm run dev:shots`), then run the spec from `e2e/` with `DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174`. It runs chapter 3 only, on a fixture call, and never opens the customer page.

## Demo data

Synapse Bank and its customers are fictional. A "Demo data" tag stays on screen. The persona's values come from the seeded callers file at run time and are typed into password fields. The one-time code is blurred from the first frame it enters the page. Call and trace ids on the console are cut to dots plus their last 4 characters.

## Chapters

| Time | Chapter |
|---|---|
| 0:10 | Prove who you are |
| 1:06 | Freeze the card |
| 1:36 | Supervisor view |

## Takes

| Run | Result |
|---|---|
| Take 1, 2026-12-04, live | Passed: 2:04, -16.1 LUFS, no refused attempts, throwaway customer removed afterwards. Owner: not in sync (waiting lines played after the reply was already on screen) |
| Take 2, 2026-12-04, live | Passed: 1:53, -16.0 LUFS. Owner: not in sync (the verification request was not narrated), chat cut off |
| Two runs, 2026-12-04, live | Not staged: late or clipped beats in one; in the other the assistant asked its own freeze question first |
| Take 3, 2026-12-04, live | Staged for review: 2:16, -16.4 LUFS, 20 customer-screen changes narrated, 0 clipped, no refused attempts, throwaway customer removed afterwards |

## Before recording

- The Main line needs a version with a `freeze_confirm` step. Take 1 ran on `main_line` v004.
- The refused hand-off showed on every lost-card chat in j1, but not in take 1, 2 or 3. The spec handles both cases with two lines (`sup-refused`, `sup-refusals`).
- The read-back's wording comes from code (`CHAT.readback`, "I'll freeze your debit card ending ... Shall I go ahead?"). A model may first ask its own freeze question. The spec then uses `ask-first`, `yes-first` and `readback-after`. Take 3 did not take that path.
- `DEMO_STOP_BEFORE_YES=1` rehearses up to the yes.
