# Dispute goes to a person: by hand

Redo the demo yourself with one chat: a customer asks to dispute a charge, the assistant hands the chat over, and a staff member takes it. You need two browser windows. Logins are in `secrets/demo-roster.md` (agent role: `demo-agent-1`); never paste a password anywhere else.

## Before you start

- The demo stack runs with `ESCALATION_HUMANS=1`, set up as in `demos/demo.md` "Before you start".
- No other agent is signed in or Ready, and nobody is waiting.

| What | URL |
|---|---|
| Customer page | http://help.localhost:8901/ |
| Console | http://127.0.0.1:8900/ |

## Steps

1. Window A: open the console, sign in as `demo-agent-1`, open Desk. Expect "Agent desk" and "You are offline".
2. Window A: press Away, pick Break, press Go away. Expect "Away: Break". The chat will queue, not go to "nobody free".
3. Window B: open the customer page. Under "What is your call about?", pick "Dispute a charge".
4. Window B: in the Message box type `I want to dispute a charge on my card.` and press Enter.
5. Window B: expect an assistant reply "I'll get a member of our team for you. It may take a minute or two." and the alert "Waiting for a person" with "A person will join this chat soon.". If the assistant asks a question back instead, answer it once and note it: the demo claims the hand-over happens unprompted.
6. Window A: press Ready. Expect a "Chat offer" with Why (for example `cannot_help`), Trigger `caller_request`, a Summary sentence such as "The assistant could not help the caller." and the badge "not verified". The offer ends in about 20 s.
7. Window A: press Accept. Expect the transcript with your question and "What was said. Sensitive values are hidden."
8. Window B: expect "A colleague has joined the chat".
9. Window A: type a reply in "Your reply to the caller", press Send. Expect "Sent.".
10. Window A: press Hand back to AI. Expect "How did it end".
11. Window B: expect "The person has left. The assistant is helping you again."
12. Window A: pick Resolved, press Save wrap-up. Expect "No one is waiting for you" and Ready pressed.

## Reset

1. Window B: press End chat, then End chat in the alert.
2. Window A: press Offline. Expect "You are offline".

Nothing else changes: no dispute is opened, the chat stays as a call record, and the wrap-up is kept.
