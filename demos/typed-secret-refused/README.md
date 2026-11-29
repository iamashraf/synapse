# Typed secret refused

> Status: not recorded. The spec and narration are written; no live take or fixture dry run has run.

A card number typed in the open chat box is refused before it is stored, and it never reaches the call record. The customer sees "Message not sent", no chat message, and the text left in the box. A normal question then goes through, and the supervisor's transcript holds only that question. Two seats, about 1 minute, 15 narrated lines.

## What it shows

| Chapter | Seat | On screen | Function ids |
|---|---|---|---|
| Open | Customer | Title card | |
| 1 A card number in the chat box | Customer | Radio "Branch hours and fees"; the hint "Never type your PIN or card number in chat."; a made-up card number typed; the alert "Message not sent" with "We could not send that message. Check it for private details such as card numbers and try again."; no chat message; the text still in the box; "Try again" | CU15 |
| 2 A normal question | Customer | The question sent and answered; End chat | CU2 |
| 3 Supervisor view | Supervisor | Live wall, filter Ended; the chat's row; the call page transcript with the question and without the card number message | SV2 |

The spec asserts each narrated claim before its line: the hint text, the alert title and body, zero chat messages after the refusal, the box still holding the text, the alert gone after Try again, one chat message after the question, and a transcript that holds the question but not "card number is" or any group of the made-up digits.

## What it does not show

- That every secret is caught. The check is English only and pattern based (ADR 0092). Other refused shapes, such as "pin 123" or a lone 6-digit code, are not shown.
- The refusal in the console. Call-state audits it as a refused `message` row, but no console screen lists that row. Refused attempts on the call page covers other acts and would read "No refused attempts on this call".
- Ordinary numbers being masked ("order 12345" shown as "order [number withheld]").
- The private field used during verification. This line has no verification, so no field can open.

## Seats and logins

| Seat | Login (from `secrets/demo-roster.md`) | Window |
|---|---|---|
| Customer | None. No caller id | Customer page |
| Supervisor | The supervisor login | Console `/wall` |

## State it needs

- The live demo stack. No demo flags beyond the customer page.
- The line "Branch hours and fees" (`general_line`, no verification tool).
- Optional: the document `guide-opening-hours-contact` approved, so the answer to the question cites it. The narration does not quote the answer.
- Clips made: `scripts/demo_narration.sh typed-secret-refused`.
- Nobody else ends a chat or call while the take runs. The spec opens the newest ended wall row and fails unless its transcript holds the question.

## State it changes

| Change | Lasts | Clean up |
|---|---|---|
| One chat record with the question and its answer | For good | None |
| One refused-message audit row (reason, never the text) | For good | None |
| One or two model calls (the answer) | | None |

No caller id is used and no bank row changes. The demo can be repeated at any time.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/typed-secret-refused
scripts/demo_narration.sh typed-secret-refused
cd e2e && DEMO_CONFIRM=1 perl -e 'alarm 480; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/typed-secret-refused.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D demos/typed-secret-refused/typed-secret-refused-demo.mp4 \
  --seat customer=$D/customer.webm --seat supervisor=$D/supervisor.webm
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` to the main checkout's file.

Dry run offline: start the fixture console (`cd synapse/console/web && npm run dev:shots`), then run the spec from `e2e/` with `DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174`. It runs chapter 3 only, on a fixture call, and never opens the customer page.

## Demo data

Synapse Bank and its customers are fictional. The card number `1234 5678 9012 3456` is made up and shows on screen in the box. A "Demo data" tag stays on screen. Call and trace ids on the console are cut to dots plus their last 4 characters.

## Chapters

| Time | Chapter |
|---|---|
| tbd | A card number in the chat box |
| tbd | A normal question |
| tbd | Supervisor view |

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet |

## Before recording

- UNVERIFIED live: the refusal on the page. From source, call-state answers 422 (`CHAT_STATUS["pin_or_card"]`, `synapse/callstate/app.py`), the gateway maps it to 422 `refused` (`synapse/customer/app.py`), and the page shows `e_refused` (`customer/src/ui/ErrorAlert.tsx`). No live run has shown it.
- Checked offline: `chat_secret()` refuses the card text and lets the question through.
- UNVERIFIED: the session starts before the refused send (`useCaller.ts` `sendMessage`), and the chat reaches the wall once the question is stored. The spec waits up to 60 s for the row.
- UNVERIFIED: the plan length is 0:45. With the supervisor beat this script runs about 1 minute.
