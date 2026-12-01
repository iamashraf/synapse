# Builder chat drafts a flow: do it by hand

You need the studio assistant running and model credit. Addresses are from [demo.md](../demo.md#addresses).

## Steps

1. Sign in to the console as `demo-admin-1`. Open Builder chat. Expect the note "Nothing is activated by chat".
2. Press Start chat. Expect "No messages yet".
3. Send: Make a flow called bd12_hours_x that greets the caller, answers branch opening hours from the documents, and hands to a person if they ask. Wait until the assistant job says Done.
4. Expect a proposal card for the flow with Waiting for you and a list of changes.
5. Press Save as draft. Expect "Draft saved." and "Saved as draft" with an Open in Workflows link.
6. Press Review draft. Expect Valid.

## Reset

None. The draft stays in the studio store (no delete). Names carry a random suffix, so a retake makes a new one.
