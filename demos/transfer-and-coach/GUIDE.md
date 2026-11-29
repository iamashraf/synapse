# Transfer and coach: by hand

Redo the demo yourself with one phone call: an agent transfers it to Specialists, a second agent takes it, the supervisor whispers, takes it over and hands it back to the assistant. You need four browser windows (or profiles) and a microphone on each. Logins are in `secrets/demo-roster.md` (agent role: `demo-agent-1` and `demo-agent-2`, supervisor role: `demo-sup-1`); never paste a password anywhere else. Use a headset for the whisper.

## Before you start

- The demo stack runs with `ESCALATION_HUMANS=1`, set up as in `demos/demo.md` "Before you start". The demo seed adds the Specialists queue.
- No agent is Ready, nobody is waiting, no call is live.

| What | URL |
|---|---|
| Customer page | http://help.localhost:8901/ |
| Console | http://127.0.0.1:8900/ |

## Steps

1. Window A: sign in to the console as `demo-agent-1`, open Desk. Press Away, pick Break, press Go away. Expect "Away: Break".
2. Window B: sign in as `demo-agent-2`, open Desk. Expect "You are offline".
3. Window C: open the customer page, Call us, pick "Talk to a person", press Call us, allow the microphone. After the greeting, say "I would like to talk to a person, please." Expect the assistant to say it is getting a person.
4. Window A: press Ready. Expect a "Voice call offer" with Summary "The caller asked for a person.". It ends in about 20 s.
5. Window A: press Accept, then Join audio at once. Expect "You are on the call.".
6. Window B: press Ready. The Specialists queue needs someone Ready, or it reads "Nobody ready".
7. Window A: press Transfer. Expect the dialog "Transfer to another queue" with "The customer waits in the new queue. You move to wrap-up." Pick Specialists, press Transfer. Expect "Transferred to Specialists.".
8. Window B: expect a "Voice call offer" with "Transferred from General" and Trigger "Transferred". It ends in about 20 s. Press Accept, then Join audio at once. Expect "You are on the call.".
9. Window D: sign in as `demo-sup-1`, open Live wall, open the call's row.
10. Window D: under "Monitor this call" press Whisper to agent. Expect "Whisper is open. Your microphone is off until you press Talk.".
11. Window B: expect "A supervisor is whispering to you. The caller cannot hear it.".
12. Window D: press Talk, say a tip. Expect "You are talking to the agent only.". Window B hears it; window C does not. Press Stop monitoring.
13. Window D: in "Take over this call" press Take over. Expect "The agent on this call goes to wrap-up and you take the call on your desk." Press Take over.
14. Window D: the call opens on your desk. Press Join audio within 20 s, or the call goes back to the AI. Expect "You are on the call.".
15. Window D: press Hand back to AI, pick Resolved, press Save wrap-up. Expect "You are offline".

## Reset

1. Window C: press End call.
2. Window A: press Save wrap-up, then Offline. Expect "You are offline".
3. Window B: reload Desk (it is not told of the take-over). Save the wrap-up if it shows, then press Offline.

Nothing else changes: the call stays as a record, and the transfer, take-over and wrap-ups are kept in the audit log.
