# Who froze the card, by hand

These steps start from an ended call that froze a card and work backwards to the act, the approval, the agent and the records. Nothing is changed.

You need the console (supervisor login from `secrets/demo-roster.md`) and Langfuse (`admin@synapse.local`, password in `.secrets/langfuse/admin_password`). Addresses are in `demos/demo.md`, Addresses. An ended call that froze a card must exist: run [freeze-a-card-in-chat](../freeze-a-card-in-chat/GUIDE.md) first.

## Steps

1. Console: open the call page of the ended call by address, `http://127.0.0.1:8900/wall/<call id>`. The wall lists only calls that ended while it was open, so an older call is opened by address.
   Expect: "Chat ended" or the ended banner, and the panel Account actions.
2. In Account actions, find "Card frozen". Expect Done and a time. Above it: "Freeze read back" and "Caller confirmed the freeze".
3. In the Transcript, find the caller's yes.
4. In Path, read the steps. Expect `front`, `lost_card`, `freeze_confirm`, with the events between them.
5. In Details, read Flow (`main_line@vNNN`), Handled by (`lost_card`) and Open trace.
6. In Refused attempts, find "Hand-off to a specialist", Refused.
7. Open Audit log. In Action type `handoff` and press Apply filters.
   Expect: a row with actor `callstate`, resource `call:~` and six characters, outcome `refused`.
8. In Action type `calls.watch` and in Actor your own user name, then Apply filters.
   Expect: your newest row, the time you opened the call page.
9. Press Open trace on the call page (step 5), or open Langfuse and sign in.
10. In the trace's search box type `request_freeze` and open the span.
    Expect: Input `card` with a value like `card-1`. In Metadata: `agent` is `lost_card`, and the tool description says the system "does the freeze itself".
11. Search `freeze_card` and open the span `callstate POST /calls/{call_id}/action/freeze_card`.
    Expect: `resourceAttributes.service.name` `callstate` and `attributes.synapse.outcome` `allowed`.
12. Search `llm_request` and open one whose `agent` is `lost_card`.
    Expect: `model` with a model name.
13. Search `transfer` and open each. One has `agent` `front_door` at the time of the refused hand-off.

Stay inside the `synapse` project in Langfuse. Another tenant shares it. The Audit log has no row for the freeze itself: see the README, gaps.

## Reset

Nothing to reset. Reading the call adds a `calls.watch` audit row.
