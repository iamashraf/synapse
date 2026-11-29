# After hours: by hand

Redo the demo yourself: a customer asks for a person while the team's queue is closed, then, once it opens, a staff member sees "Closed now" in the Transfer dialog. You need the owner for the hours edit (README, Owner steps), and two browser windows. Logins are in `secrets/demo-roster.md` (agent `demo-agent-1`); never paste a password anywhere else.

## Before you start

- The demo stack runs with `ESCALATION_HUMANS=1` and `SYNAPSE_DEMO_SEED=1`, set up as in `demos/demo.md` "Before you start".
- No other agent is signed in or Ready, and nobody is waiting.
- The owner ran README step 3: General opens at a printed time (UTC) a few minutes from now, Specialists is closed.

| What | URL |
|---|---|
| Customer page | http://help.localhost:8901/ |
| Console | http://127.0.0.1:8900/ |

## Steps

1. Window A: open the console, sign in as `demo-agent-1`, open Desk. Press Away, pick Break, press Go away. Expect "Away: Break". Keep this window open: with nobody signed in, the customer hears "There's no one on the team free right now" instead.
2. Window B, before the printed time: open the customer page, Chat with us. Do not pick a line. Press the topic "Talk to a person".
3. Window B: expect "Our team isn't available at the moment, so I'll keep helping you myself." and no "Waiting for a person" alert. Press End chat, then End chat in the alert.
4. Wait until the printed time has passed.
5. Window B: reload the page, Chat with us, press "Talk to a person". Expect the alert "Waiting for a person".
6. Window A: press Ready. Expect a "Chat offer". Press Accept.
7. Window A: press Transfer. Expect the dialog "Transfer to another queue" with Specialists marked "Closed now", and the Transfer button blocked with "Pick a queue first.".
8. Window A: press Keep the call, then Hand back to AI. Pick Resolved, press Save wrap-up.

## Reset

1. Window B: press End chat, then End chat in the alert.
2. Window A: press Offline. Expect "You are offline".
3. The owner runs the README restore step. Both queues must read `"always"` again.
