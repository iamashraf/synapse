# Nobody free right now: by hand

Redo the demo yourself with one chat: a customer asks for a person while nobody is Ready, waits, then types "carry on". You need three browser windows (one can be a private window). Logins are in `secrets/demo-roster.md` (agent `demo-agent-1`, supervisor `demo-sup-1`); never paste a password anywhere else.

## Before you start

- The demo stack runs with `ESCALATION_HUMANS=1`, set up as in `demos/demo.md` "Before you start".
- No other agent is signed in, and nobody is waiting.

| What | URL |
|---|---|
| Customer page | http://help.localhost:8901/ |
| Console | http://127.0.0.1:8900/ |

## Steps

1. Window A: sign in as `demo-agent-1`, open Desk. Press Away, pick Break, press Go away. Expect "Away: Break". Leave this window open for the whole run: a closed desk counts as signed out after 45 s, and then the customer hears "There's no one on the team free right now" instead of a queue.
2. Window B: sign in as `demo-sup-1`, open Queue and agents. Expect "Nobody is waiting. Callers who ask for a person appear here.", Ready agents 0, and one agent row "Not ready".
3. Window C: open the customer page, Chat with us. Do not pick a line. Press the topic "Talk to a person". Expect your message "I want to talk to a person.".
4. Window C: expect "I'll get a member of our team for you. It may take a minute or two." and the alert "Waiting for a person" with "A person will join this chat soon.".
5. Window B: expect a row under "Waiting for a person" with "Queued" and "Asked for a person".
6. Window C: type `Is anyone there yet?` and press Enter. Expect "Our team hasn't picked up yet, and I can't help while you wait. You can keep holding, or say carry on and I'll help you myself. You can also start a chat or call back later.".
7. Window C: type `Carry on, please.` and press Enter. Do not press "Keep chatting with the assistant": it only hides the alert, and the chat stays queued. Expect the alert to go and a new assistant reply.
8. Window B: expect the row to leave the waiting list.

## Reset

1. Window C: press End chat, then End chat in the alert.
2. Window A: press Offline. Expect "You are offline".

Nothing else changes: the chat stays as a call record, and the cancelled escalation is kept.
