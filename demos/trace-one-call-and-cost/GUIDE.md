# Redo trace-one-call-and-cost by hand

You need two browser windows: the console (supervisor login from `secrets/demo-roster.md`) and the customer page (a private window). Then Langfuse, signed in as `admin@synapse.local` with the password in `.secrets/langfuse/admin_password`. Addresses are in `demos/demo.md`, Addresses. The local CA must be trusted (tutorial 03).

## Steps

1. Console: open http://127.0.0.1:8900/wall and sign in with the supervisor login. Keep it open.
   Expect: the Live wall. It lists calls that are live now. A call that ends stays listed under Ended only while this page stays open.
2. Customer window: open http://help.localhost:8901/ and open Chat with us.
3. Type `I would like to borrow 15000 pounds. What rate would I pay?` and press Enter.
   Expect: the assistant answers in the chat.
4. Press End chat and confirm.
5. Console: press the Ended filter, then open the chat that just ended.
   Expect: "Chat ended". In the transcript, the amount reads "[number withheld]".
6. On the same page, find Trace id and Open trace.
7. Scroll to LLM cost.
   Expect: a table by role and a Total. If it says "No cost recorded yet", reload: cost is written when the call ends.
8. Open LLM cost from the menu and press Last day.
   Expect: By role, with a Calls column and a Total.
9. Press Open trace on the call page (step 6), or open https://127.0.0.1:3000/ and sign in.
   Expect: the call's trace. If the spans are missing, wait a minute and reload: they are sent when the session closes.
10. Find `agent_session`, then open an `llm_node`.
    Expect: in its text, the amount reads "[number withheld]".

Stay inside the `synapse` project in Langfuse. Another tenant shares this Langfuse: do not change its organization, project or settings.

## Reset

Nothing to reset. The chat record, its trace and its cost rows stay for good.
