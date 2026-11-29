# Freeze a card in chat: do it by hand

These steps repeat the demo without the spec. You need two browser windows: one for the customer, one for the supervisor. Addresses are from [demo.md](../demo.md#addresses).

## Before you start

- The demo stack is up, with the demo customer page (it shows a Demo phone panel).
- Dee Demo (C2004) exists and nobody has called as her yet (see [Reset](#reset)). A frozen card stays frozen.
- Open `.secrets/demo/seed-callers.env` and note Dee Demo's customer ID and date of birth. Never paste them anywhere.
- The supervisor login is in `secrets/demo-roster.md`.

## Steps

1. In the supervisor window, open http://127.0.0.1:8900/ and sign in with the supervisor login. Open Live wall (`/wall`). Expect the list of live calls. Leave it open: the wall lists an ended call only if it was open while the call was live.
2. In the customer window, open http://help.localhost:8901/. Expect the status "Not yet verified".
3. In Chat with us, press the topic "Lost or stolen card". Expect your message "I lost my debit card." and, after a few seconds, a private Customer ID field.
4. Expect the checklist "Verification progress": Customer ID, Date of birth, One-time code.
5. Type Dee Demo's customer ID in the private field and press Enter. Expect dots while you type, then "[customer ID withheld]" in the chat.
6. Type Dee Demo's date of birth when the Date of birth field appears, and press Enter. Expect "[date of birth withheld]" in the chat.
7. Read the code on the Demo phone panel. Type it in the One-time code field and press Enter. Expect the status "We have confirmed it is you". The code is not shown in the chat.
8. Wait for the assistant to read the freeze back. Expect a question that names the card as "ending [number withheld]".
9. Type `Yes, freeze it.` and press Enter. Expect a reply that says the card is now frozen.
10. Press End chat, then End chat again in the confirm strip. Expect "Chat ended".
11. In the supervisor window, press the filter Ended. Expect the chat at the top, type Chat, tier strong_verified. Open it.
12. On the call page, expect Verification "strong_verified".
13. In Account actions, expect three rows, each Done: "Freeze read back", "Caller confirmed the freeze", "Card frozen".
14. In Refused attempts, expect either "No refused attempts on this call" or one "Hand-off to a specialist" row. The assistant asks for the hand-off before the customer is verified, and call-state refuses it.
15. In the transcript, expect the typed values as withheld, never the ID or date of birth.

## Reset

Dee Demo's card stays frozen. The bank has no unfreeze, so she is used up after one run.

- To repeat with the spare caller: the owner erases C2001 to C2003 on `/admin/privacy` as the superuser, then runs `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh` from the main checkout. Use Cy Demo's values in steps 5 to 7.
- To get Dee Demo back: the owner erases C2004 to C2006, then runs `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh all`. All six callers get new values in `.secrets/demo/seed-callers.env` ([details](../reseed-demo-callers.md)).
