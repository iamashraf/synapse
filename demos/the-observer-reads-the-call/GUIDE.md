# The observer reads the call: do it by hand

Needs the `observer` service running with model access (README, "Before recording"). Without it no alert appears.

## Before you start

- Logins: the supervisor role from `secrets/demo-roster.md`. The customer page needs none.
- Addresses: customer page http://help.localhost:8901/, console http://127.0.0.1:8900/ ([demo.md, Addresses](../demo.md#addresses)).
- No live call and no alert. Made-up words only.

## Steps

1. Supervisor window: open Alerts.
   Expect: "No alerts right now".
2. Customer window: open Chat with us, pick "Branch hours and fees", send "When is a branch open on Saturday?". Wait for the answer.
3. Supervisor window: open Live wall, then the chat's row.
   Expect: State "Live", your question and the answer on the transcript.
4. Supervisor window: open Alerts.
   Expect: still "No alerts right now".
5. Customer window: press End chat and confirm. Open a new chat on the same line.
6. Send, waiting for each answer: "I have been charged a fee again, and nobody has explained why." Then "This is the third time I have called about it. I am really fed up." Then "This is unacceptable. I am angry and I want this fixed now."
7. Supervisor window: wait about 15 seconds, then reload Alerts.
   Expect: one row, "Needs attention", "See the call for details". It does not say which mood.
8. Press Open call.
   Expect: State "Live", no lock, an answer after each of your lines.
9. Customer window: press End chat and confirm.
   Expect on the supervisor's page: "Chat ended. ... This call is over."
10. Supervisor window: reload Alerts.
    Expect: "No alerts right now".
11. Open Quality, then the chat.
    Expect: "Signals and timings", "No signals on this call."

## Reset

Nothing to reset. The chat records stay. The owner stops the `observer` service afterwards.
