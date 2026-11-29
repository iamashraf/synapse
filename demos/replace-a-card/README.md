# Replace a card

> Status: not recorded. The spec and narration are written; no live take or fixture dry run has run.

A replacement card is ordered only after the customer's yes, and asking again gets "already ordered". The customer verifies in chat on the line "Replace a card" and hears the order read back first. A supervisor then reads the call page: three Done action rows and one order. Two seats, about 1:45 (plan: 1:30), 21 narrated lines.

## What it shows

| Chapter | Seat | On screen | Function ids |
|---|---|---|---|
| Open | Customer | Title card | |
| 1 Ask and prove who you are | Customer | Radio "Replace a card"; the typed request; Customer ID and Date of birth in a private field (dots); "[customer ID withheld]"; the Demo phone panel (code blurred); status "We have confirmed it is you" | CU2, CU3, CU4 |
| 2 Order the card | Customer | The read-back "I'll order a replacement for your debit card ending [number withheld]. Shall I go ahead?"; "Yes, please."; the reply "... is on its way."; a second ask; the answer "already ordered"; End chat | CU6 |
| 3 Supervisor view | Supervisor | Live wall, filter Ended; the chat's row; Account actions: "Replacement read back", "Caller confirmed the replacement", "Replacement ordered", each Done; one order row; a Refused "Replacement read back" row if the second ask reached call-state | SV3, AG4 |

The spec asserts each narrated claim before its line: the radio checked, the withheld chat messages, the blurred code, the status text, the read-back's fixed words and "[number withheld]", "is on its way", "already ordered", the wall row, the three Done rows and exactly one "Replacement ordered" row. Checks after the yes are soft, so a late miss still finishes the take.

## What it does not show

- A card being made or delivered. "On its way" is the bank's wording only.
- A freeze. This line has no freeze tool.
- The card number or its last four. Both stay withheld.
- Refused attempts. The freeze demo shows that panel.
- How the yes is judged. Code decides it (`answer()` in `synapse/workers/common.py`, ADR 0005), but no screen shows that, so the narration does not say it.

## Seats and logins

| Seat | Login (from `secrets/demo-roster.md`) | Window |
|---|---|---|
| Customer | None. Persona Eli Demo (C2005) from `.secrets/demo/seed-callers.env` (`DEMO_PERSONA` overrides) | Customer page |
| Supervisor | The supervisor login | Console `/wall` |

## State it needs

- The live demo stack with the demo customer page (`STACK_DEMO=1`, for the Demo phone panel) and `SYNAPSE_CHAT_VERIFY=1`.
- The line `replace_card` on a `replace_card_line` version with the `order_confirm` step (v001 and v002 both have it).
- Eli Demo exists, with an active debit card and no earlier order. He has one debit card, so the assistant need not ask which card.
- Clips made: `scripts/demo_narration.sh replace-a-card`.
- Nobody else ends a chat or call while the take runs. The spec opens the newest ended wall row and fails unless its transcript holds the request.

## State it changes

| Change | Lasts | Clean up |
|---|---|---|
| One `card_orders` row for Eli Demo's debit card (one-way) | For good | Only an erase of C2004 to C2006 and `demo_reseed.sh all` |
| One verified chat, with its call record and about 4 to 6 model calls | For good | None |
| A memory record of the verified chat | 90 days | Erase C2005 on `/admin/privacy` |

## Owner steps

1. Check that the fresh callers exist: `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh add-callers` from the main checkout ([details](../reseed-demo-callers.md#fresh-callers-c2004-to-c2006)).
2. Check that no earlier take or rehearsal has called as Eli Demo.

Retake: the one spare in a cycle is Cy Demo (C2003), shared with CX01. Erase C2001 to C2003, run `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh`, then run with `DEMO_PERSONA='Cy Demo'`. Cy has a debit and a credit card, so the assistant may ask which one: rehearse that path first.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/replace-a-card
scripts/demo_narration.sh replace-a-card
cd e2e && DEMO_CONFIRM=1 perl -e 'alarm 720; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/replace-a-card.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D demos/replace-a-card/replace-a-card-demo.mp4 \
  --seat customer=$D/customer.webm --seat supervisor=$D/supervisor.webm
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_CALLERS` and `DEMO_ROSTER` to the main checkout's files.

Dry run offline: start the fixture console (`cd synapse/console/web && npm run dev:shots`), then run the spec from `e2e/` with `DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174`. It runs chapter 3 only, on a fixture call, and never opens the customer page.

## Demo data

Synapse Bank and its customers are fictional. A "Demo data" tag stays on screen. The persona's values come from the seeded callers file at run time and go into password fields. The one-time code is blurred from the first frame it enters the page. Call and trace ids on the console are cut to dots plus their last 4 characters.

## Chapters

| Time | Chapter |
|---|---|
| tbd | Ask and prove who you are |
| tbd | Order the card |
| tbd | Supervisor view |

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet |

## Before recording

- UNVERIFIED: Eli Demo (C2005) exists in the live bank (`add-callers` needs podman, not run).
- UNVERIFIED: the live version of the `replace_card` line. The repo's `flows/entrypoints.json` says v001; the guides say v002.
- UNVERIFIED: the assistant reads the order back by itself after verification. The flow hands off to `lost_card` (`TRANSFER_LINE`), whose model must call `order_replacement_card`. If it asks "which card" or asks in its own words, the spec stops at the read-back wait. Nothing is ordered before the yes, so that failure does not use up the caller.
- UNVERIFIED: the chat read-back shows "[number withheld]". In chat the order lines use the spoken wording (`lines.order_readback`, the last four as number words). `synapse/callstate/transcript.py` `mask()` turns them into "[number withheld]" (checked offline), but the page stream has not been seen live for an order.
- UNVERIFIED: the answer to the second ask. Code says "A replacement for that card has already been ordered." when the model calls the tool again (`ORDER_ALREADY`). The model may instead answer from `list_cards`, which marks the card as ordered. The spec matches "already ordered" softly.
- UNVERIFIED: a Refused "Replacement read back" row after the second ask. It is narrated only if it is on screen (`sup-refused-again`).
- The yes text is "Yes, please." "Yes, order it." would be judged unclear (checked offline with `answer()`).
- There is no stop-before-yes switch. Rehearse on the fixture console, or on the spare caller.
