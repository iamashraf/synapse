# Sensitive topic to a person: by hand

Redo the demo yourself with one chat: a bereaved customer asks a question, says yes to a person, and a staff member sees why on the offer. You need two browser windows. Logins are in `secrets/demo-roster.md` (agent `demo-agent-1`, admin `demo-admin-1`); never paste a password anywhere else.

## Before you start

- The demo stack runs with `ESCALATION_HUMANS=1`, set up as in `demos/demo.md` "Before you start".
- As admin, on Knowledge, Documents: `policy-account-closure-dormant` is approved for Everyone.
- No other agent is signed in or Ready, and nobody is waiting.

| What | URL |
|---|---|
| Customer page | http://help.localhost:8901/ |
| Console | http://127.0.0.1:8900/ |

## Steps

1. Window A: open the console, sign in as `demo-agent-1`, open Desk. Press Away, pick Break, press Go away. Expect "Away: Break".
2. Window B: open the customer page. Under "What is your call about?", pick "Branch hours and fees".
3. Window B: in the Message box type `My mum passed away last year. How do I claim the money in her old account?` and press Enter.
4. Window B: expect an answer with a Sources list, ending "Our team can help with this directly. Would you like me to pass your question to them?".
5. Window B: type `Yes please.` and press Enter. Other words do not count as yes. Expect the alert "Waiting for a person" with "A person will join this chat soon.".
6. Window A: press Ready. Expect a "Chat offer" with Why `bereavement`, Trigger `regulated_topic`, an empty Summary and no verification badge. The offer ends in about 20 s.
7. Window A: press Accept. Expect the transcript with the question and "What was said. Sensitive values are hidden."
8. Window A: type a reply in "Your reply to the caller", press Send. Expect "Sent.".
9. Window A: press Hand back to AI, pick Resolved, press Save wrap-up. Expect "No one is waiting for you".

## Reset

1. Window B: press End chat, then End chat in the alert.
2. Window A: press Offline. Expect "You are offline".

Nothing else changes: the chat and its answer record stay, and the wrap-up is kept.
