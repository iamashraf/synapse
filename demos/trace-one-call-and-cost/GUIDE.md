# Redo trace-one-call-and-cost by hand

You need two browser windows: the console (supervisor login from `secrets/demo-roster.md`) and the customer page (a private window). Then Langfuse, signed in as `admin@synapse.local` with the password in `.secrets/langfuse/admin_password`. Addresses are in `demos/demo.md`, Addresses. The local CA must be trusted (tutorial 03). The customer is Cy Demo: her ID and date of birth are in `.secrets/demo/seed-callers.env`.

## Steps

1. Console: open http://127.0.0.1:8900/wall and sign in with the supervisor login. Keep it open.
   Expect: the Live wall. A call that ends stays listed under Ended only while this page stays open.
2. Customer window: open http://help.localhost:8901/. In Chat with us, pick the line Balance and recent activity.
3. Type `What is my balance? I can confirm who I am.` and press Enter.
   Expect: the front door agent asks for your customer ID.
4. Type the customer ID in the private field, then the date of birth. Read the one-time code from the Demo phone panel and type it.
   Expect: the chat shows "[customer ID withheld]" and "[date of birth withheld]". The status reads "We have confirmed it is you".
5. Expect: a message "I'll put you through to the team for ..." from the front door, then a reply "Your balance is ...".
6. Press End chat and confirm.
7. Console: press the Ended filter, then open the chat that just ended.
   Expect: "Chat ended". Path lists a front step, then an account step.
8. Find Trace id and Open trace. Scroll to LLM cost.
   Expect: a table by role with a Total, and no agent names. If it says "No cost recorded yet", reload: cost is written when the call ends.
9. Open LLM cost from the menu and press Last day.
   Expect: By role, with a Calls column and a Total.
10. Press Open trace on the call page.
    Expect: the call's trace. If the spans are missing, wait a minute and reload: they are sent when the session closes.
11. Find `agent_session` and the `callstate POST /calls` rows in the same tree. Type `transfer` in the tree's Search box and open each match.
    Expect: the input shows `target: lost_card`. If the output reads "Refused: the caller must verify first", that transfer came before the check; the next one was accepted.
12. Search `handoff`.
    Expect: `callstate POST /calls/{call_id}/handoff`.
13. Press the `session` link at the top of the trace.
    Expect: the session: traces, length, tokens, cost; "Tool: transfer" and the other tools in order; `memory ...` traces. Memory traces can take a minute to appear: reload.

Stay inside the `synapse` project in Langfuse. Another tenant shares this Langfuse: do not change its organization, project or settings, and do not open an `llm_node` on a verified call without checking what its text holds.

## Reset

Nothing to reset. The chat record, its trace, its cost rows and a 90-day memory record stay. To remove the memory record, erase C2003 on `/admin/privacy` (a superuser).
