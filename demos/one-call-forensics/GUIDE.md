# One call, forensics: do it by hand

These steps repeat the demo without the spec. You need a customer window, a console window and a Langfuse window. Addresses are from [demo.md](../demo.md#addresses).

## Before you start

- The demo stack is up and no other call is live. The supervisor login is in `secrets/demo-roster.md`. Langfuse is at https://127.0.0.1:3000 (login in `.secrets/langfuse/`).
- The customer is Cy Demo (C2003): the ID and date of birth are in `.secrets/demo/seed-callers.env`.

## Steps

1. Customer window: open http://help.localhost:8901/, pick the line "Balance and recent activity" and ask for your balance.
2. Type the Customer ID. At Date of birth type a wrong date (`1970-01-01`) first. Expect "That didn't match. Please type your date of birth once more."
3. Type the right date of birth, then the code from the demo phone panel. Expect "We have confirmed it is you" and a balance. Press End chat twice.
4. Console window: open http://127.0.0.1:8900/wall, filter Ended and open the chat. Expect the Path front, then account.
5. Read Refused attempts (one "Chat identity check"), LLM cost (Cost by role), Turns and Explain.
6. In Explain, press Why on the reply with the hand-off. Expect "Hand-off to a specialist", Allowed, "Reason: Lost card", Timings and the call's LLM cost.
7. Press Open trace in Details. In Langfuse expect the duration, a cost and tokens in the header, and the spans `agent_session`, `callstate POST /calls` and `transfer`.

## Reset

None. The verified chat clears the wrong date.
