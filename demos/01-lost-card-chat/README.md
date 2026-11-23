# Demo 1: lost card in chat

Status: use case written, Playwright spec written. Not yet recorded or validated by the owner.

A caller reports a lost debit card in the chat on the caller page. The agent verifies who the caller is, freezes the card after a read-back, and orders a replacement after a second read-back. A supervisor then reviews the call in the console. It shows verification, tool gates, confirmations and the call actions panel in one short conversation.

## Use case

- Who: a bank customer (fictional persona, "Cy Demo" in the seed) who cannot find their debit card.
- Goal: stop anyone using the card, then get a new one.
- Why it matters: the agent changes the account only after strong verification and only after the caller says "yes" to a read-back. Every step is gated and logged.

## Actors

| Actor | Role |
|---|---|
| Caller | Types in the caller page chat |
| Front-door agent | Greets, checks verification, hands over |
| Lost-card agent | Lists cards, freezes, orders the replacement |
| Call-state | Decides whether each tool may run and writes the audit rows |
| Supervisor | Reviews the call in the console afterwards |

## Flow and version

The chat runs on the `main` line (the page's default). Its flow hands the caller to the lost-card team. The tutorial's line `lost_card` uses flow `lost_card_line`, which has the same steps.

- Live, `main_line` v005 hands to a lost-card step with the same tools, including `order_replacement_card`.
- Live, `lost_card_line` is v005 (active in the live `flows/registry.json` and `entrypoints.json`): front door, lost-card agent, freeze confirm, freeze, order confirm. Tools: `check_verification`, `verify_caller`, `list_cards`, `request_freeze`, `order_replacement_card`.
- The committed registry on `main` still says v002 (no order step). The files for v003 to v005 are committed. The live registry was changed locally and the commit lags.
- A fresh clone that does not publish v005 has no replacement order.

## Preconditions

- The stack is up and healthy, with staff and caller seeds in place (tutorial sections 2 and 4).
- Caller page open at `http://help.localhost:8901/`. The page is plain http on loopback. The CA matters only for Langfuse and call-state (tutorial section 3).
- The page is a demo build: it shows a demo phone panel with the one-time code.
- A seeded customer with an unfrozen debit card. The bank has no unfreeze. After one run the card stays frozen until the bank is reset (test posture) or the callers are reseeded.
  Before each take, reseed the callers: see [reseed-demo-callers.md](../reseed-demo-callers.md).
- Model access works. Speech is not used in chat.
- Staff account for the review step: the demo supervisor, from the roster.

## Steps

1. The caller opens the page. The header says "Not yet verified".
2. The caller chooses the "Chat with us" tab, then the "Lost or stolen card" button. The chat shows "I lost my debit card."
3. The agent greets the caller. A private "Customer ID" field appears. The caller types the ID. The chat shows "[customer ID withheld]".
4. A private "Date of birth" field appears. The chat shows "[date of birth withheld]".
5. A private "One-time code" field appears, with the demo phone panel above it showing the code. The caller types it. The status changes to "We have confirmed it is you".
6. The agent says "Sure, I'll put you through to the team for lost or stolen cards."
7. The caller asks to freeze the card. The agent reads back the card ending and waits. The caller says yes. The agent confirms the freeze.
8. The caller asks for a replacement. The agent reads the order back and waits. The caller says yes. The agent confirms the order.
9. The caller chooses "End chat" and confirms. The page shows "Chat ended".
10. The supervisor opens the ended chat on the live wall, then the call actions panel and the audit log.

Typed values go into password fields, so the screen shows dots. The recording blurs the demo phone code.

## Expected outcome

- Caller page: "We have confirmed it is you". No ID, date of birth or code appears in the chat log.
- Card state: the debit card is frozen. The replacement order is accepted.
- Console, as supervisor: the call detail shows the path through front door, lost card, freeze confirm and freeze, plus the transcript with private values masked. The actions panel (`call-actions`) lists `freeze_card` and `order_card`, both done.
- Audit: the console log lists staff actions, not the caller's freeze or order rows. It shows the supervisor's `login` and a `calls.watch` row for viewing the call. The demo server has no tool-call chain, so there is no chain check.
- Langfuse (`https://127.0.0.1:3000/`): one trace for the call.
- Not recorded: a freeze request before verification is refused and the agent routes back to verify.

## Not yet checked in a browser

- The browser steps have been proven only through the customer API. The spec has not run yet.
- The wording of the agent's replies. The spec matches the words "freeze", "frozen", "replacement" and "order" loosely.
- The exact audit row names and the Langfuse trace listing for new calls.
- Call-state once refused the page gateway's origin (403) when `chat_case.py` was written. A run will show whether that still happens.

## How to reproduce

The run spends model calls and freezes a live demo card. The spec refuses to start without `DEMO_CONFIRM=1`.

```sh
cd e2e
npm ci --ignore-scripts
DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/01-lost-card-chat.spec.mjs
```

| Variable | Meaning | Default |
|---|---|---|
| `DEMO_CONFIRM` | Must be `1` | none |
| `DEMO_OUT` | Where video and screenshots go | `results/demo-out` |
| `DEMO_CALLERS` | Seeded callers file | `.secrets/demo/seed-callers.env` |
| `DEMO_PERSONA` | Persona name in that file | `Cy Demo` |
| `DEMO_ROSTER` | Staff roster, for the supervisor sign-in | `secrets/demo-roster.md` |
| `DEMO_CALLER`, `DEMO_CONSOLE` | Page URLs | local defaults |

The spec reads the persona's ID and date of birth at run time and never prints them. A run is about 12 to 20 model calls, a few cents on `claude-haiku-5-5`.

## Recording

Pending owner validation. When the combined video is committed it is `lost-card-demo.mp4` in this folder: the caller's chat, then the supervisor's review. Embed: [lost-card-demo.mp4](lost-card-demo.mp4). Stills (verified, frozen, replacement, wall, audit) are listed here only once they are committed.
