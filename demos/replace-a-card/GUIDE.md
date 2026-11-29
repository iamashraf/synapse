# Replace a card: do it by hand

These steps repeat the demo without the spec. You need two browser windows: one for the customer, one for the supervisor. Addresses are from [demo.md](../demo.md#addresses).

## Before you start

- The demo stack is up, with the demo customer page (it shows a Demo phone panel).
- Eli Demo (C2005) exists and nobody has called as him yet. An order cannot be undone.
- Open `.secrets/demo/seed-callers.env` and note Eli Demo's customer ID and date of birth. Never paste them anywhere.
- The supervisor login is in `secrets/demo-roster.md`.

## Steps

1. In the supervisor window, open http://127.0.0.1:8900/ and sign in with the supervisor login. Open Live wall (`/wall`). Leave it open: the wall lists an ended call only if it was open while the call was live.
2. In the customer window, open http://help.localhost:8901/. Expect the status "Not yet verified".
3. In Call us, under "What is your call about?", tick "Replace a card". Pick the line before you type: it goes with the first message only.
4. In Chat with us, type `I need a replacement for my debit card.` in the Message box and press Enter. Expect your message and, after a few seconds, a private Customer ID field.
5. Type Eli Demo's customer ID and press Enter. Expect "[customer ID withheld]" in the chat.
6. Type his date of birth when the Date of birth field appears, and press Enter. Expect "[date of birth withheld]".
7. Read the code on the Demo phone panel. Type it in the One-time code field and press Enter. Expect the status "We have confirmed it is you".
8. Wait for the read-back. Expect "I'll order a replacement for your debit card ending [number withheld]. Shall I go ahead?"
9. Type `Yes, please.` and press Enter. Expect "Done. A replacement for your debit card ending [number withheld] is on its way." Do not add "order" or "replacement" to the yes: the check then reads it as unclear and orders nothing.
10. Type `Please order another replacement for my debit card.` and press Enter. Expect an answer that says a replacement is already ordered.
11. Press End chat, then End chat again in the confirm strip. Expect "Chat ended".
12. In the supervisor window, press the filter Ended. Expect the chat at the top, type Chat. Open it.
13. In Account actions, expect three rows, each Done: "Replacement read back", "Caller confirmed the replacement", "Replacement ordered". Expect only one "Replacement ordered" row. A Refused "Replacement read back" row may follow, from step 10.

## Reset

The order stays. Eli Demo is used up after one run.

- To repeat with the spare caller: the owner erases C2001 to C2003 on `/admin/privacy` as the superuser, then runs `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh`. Use Cy Demo's values. Cy has two cards, so answer "debit" if the assistant asks which one.
- To get Eli Demo back: the owner erases C2004 to C2006, then runs `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh all` ([details](../reseed-demo-callers.md)).
