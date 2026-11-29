# A person takes over: by hand

Redo the demo yourself with one chat: a customer asks for a person, a staff member takes the chat, replies and hands it back to the assistant. You need two browser windows. Logins are in `secrets/demo-roster.md` (agent role: `demo-agent-1`); never paste a password anywhere else.

## Before you start

- The demo stack runs with `ESCALATION_HUMANS=1`, set up as in `demos/demo.md` "Before you start".
- No other agent is Ready, and nobody is waiting.

| What | URL |
|---|---|
| Customer page | http://help.localhost:8901/ |
| Console | http://127.0.0.1:8900/ |

## Steps

1. Window A: open the console, sign in as `demo-agent-1`, open Desk. Expect "Agent desk" and "You are offline".
2. Window A: press Away, pick Break, press Go away. Expect the header "Away: Break". Nobody is Ready, so the next chat queues.
3. Window B: open the customer page, Chat with us, press the topic "Talk to a person". Expect your message "I want to talk to a person." and an assistant reply.
4. Window B: expect the alert "Waiting for a person" with "A person will join this chat soon." and the label "Waiting for a person" at the top.
5. Window A: press Ready. Expect a "Chat offer" with Summary "The caller asked for a person.", Trigger `caller_request` and the badge "not verified". The offer ends in about 20 s.
6. Window A: press Accept. Expect the transcript with "What was said. Sensitive values are hidden."
7. Window B: expect "A colleague has joined the chat" and the label "A person".
8. Window A: type a reply in "Your reply to the caller", press Send. Expect "Sent.".
9. Window B: expect your reply, marked "A person".
10. Window A: press Hand back to AI. Expect the wrap-up "How did it end".
11. Window B: expect "The person has left. The assistant is helping you again."
12. Window A: pick Resolved, press Save wrap-up. Expect "No one is waiting for you" and Ready pressed.

## Reset

1. Window B: press End chat, then End chat in the alert.
2. Window A: press Offline. Expect "You are offline".

Nothing else changes: the chat stays as a call record, and the wrap-up is kept.
