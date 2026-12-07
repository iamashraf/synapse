# People in the loop: do it by hand

You act as customer, supervisor and two agents. You need a microphone and separate browser profiles. Steps that need the graph engine in calls (B2b) do not work yet.

## Before you start

- Do [build-a-graph-flow](../build-a-graph-flow/GUIDE.md) first.
- Logins `demo-sup-1`, `demo-agent-1`, `demo-agent-2` from `secrets/demo-roster.md`. Ana Demo's values are in `.secrets/demo/seed-callers.env`.
- Customer page http://help.localhost:8901/, console http://127.0.0.1:8900/.
- This orders a replacement for Ana Demo and freezes the debit card, for good.

## Steps

1. Customer: Chat with us, line "Lost or stolen card". Type "Hi, I lost my debit card." Verify with ID, date of birth and the demo phone's code.
2. Type "Please order a replacement for my debit card." The chat says a colleague needs to check.
3. Supervisor: Approvals, Claim, Reject. The chat says it was not approved.
4. Customer: ask again. Supervisor: Claim, Approve. The chat asks you to confirm. Type "Yes."
5. Customer: type "Now please freeze my debit card." No approval appears. Type "Yes, freeze it." Supervisor: open the call, read Path taken and a "Why". End the chat.
6. Agent 1 and agent 2: open Agent desk, both Away.
7. Customer (new chat, "Dispute a charge"): type "My account was debited $10,000 and I don't know why." Agent 1: Ready, then Decline.
8. Agent 2: Ready, and wait. After 20 seconds the desk says you missed an offer. End the chat.
9. Agent 1: Away. Start a new chat and press "Talk to a person". Supervisor: open Queue and agents.
10. Customer: type "Is anyone there yet?", then "Carry on, please." End the chat.
11. Caller: Call us, line "Talk to a person", ask for a person. Agent 1: Ready, Accept, Join audio.
12. Supervisor: Live wall, open the call. Listen in, Stop monitoring, Whisper to agent, Talk, Stop monitoring.
13. Supervisor: Take over, confirm, Join audio, Hand back to AI, save the wrap-up. End the call.
14. Supervisor: Audit log, filter Action by `approval.reject`, `approval.approve`, `agent.decline`, `calls.take_over`, `monitor.start.whisper`.
15. Supervisor: Settings, read "Call routing". Change nothing.

## Reset

Set all desks Offline. Erase C2001 and reseed ([reseed](../reseed-demo-callers.md)).
