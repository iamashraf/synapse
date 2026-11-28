# Redo supervisor-shift by hand

You need three browser windows: the supervisor console, the agent desk (a second browser profile or a private window), and the customer page (another private window). Logins are the supervisor and agent rows in `secrets/demo-roster.md`. Addresses are in `demos/demo.md`, Addresses.

**Step 14 saves a quality score for good. It cannot be deleted.** Stop before it if you are only trying the steps.

## Before you start

- No live call, nobody waiting and no open alert. Check Live wall, Queue and agents, and Alerts.
- No agent is Ready on any team.

## Steps

1. Agent window: open http://127.0.0.1:8900/desk and sign in with the agent login. Set your status to Offline.
   Expect: the desk says no one is waiting for you.
2. Supervisor window: open http://127.0.0.1:8900/team and sign in with the supervisor login.
   Expect: the Team page with five state counts, and the tiles Service level and Average speed of answer.
3. Agent window: press Away, pick the reason Break, press Go away.
   Expect within 10 seconds on Team: the Not ready count goes up by one.
4. Supervisor window: open Live wall from the menu.
   Expect: "No live calls".
5. Customer window: open http://help.localhost:8901/, open Chat with us, press "Talk to a person".
   Expect on the Live wall: a new row, Type "Chat".
6. Supervisor window: open Queue and agents.
   Expect: a row "Queued, Asked for a person", Ready agents 0. If no row appears within a minute, type "Please connect me with a person." in the customer chat.
7. Wait about 30 seconds (the queue's target).
8. Supervisor window: open Alerts.
   Expect: a row "Long wait", "The caller has waited a long time for a person."
9. Agent window: press Ready, then Accept on the chat offer.
   Expect: the chat opens on the desk. On Alerts the row stays and gains "Resolved" (the list is fixed when the page loads).
10. Supervisor window: press Open call on the row.
    Expect: the chat's page, State "Live", and "I want to talk to a person." in the transcript.
11. Agent window: press Hand back to AI, pick Resolved under How did it end, press Save wrap-up, then set Offline.
12. Customer window: press End chat and confirm.
    Expect on the supervisor's chat page: "Chat ended. Customer ended the chat. This call is over. The path and transcript below are final."
13. Supervisor window: open Quality.
    Expect: "No AI verdict exists yet. Your score is the record." and the chat as Unreviewed. Open it.
    Expect: "Opening this review is recorded in the audit log."
14. Score the five items, then press Save score. **This is permanent.**
    Expect: "Score saved" and "Scored by" with your name and the time, for example "Scored by demo-sup-1, 17:26".

## Reset

Nothing to reset. The agent ends Offline (step 11). The chat record, its wrap-up, the audit rows and the score stay for good.
