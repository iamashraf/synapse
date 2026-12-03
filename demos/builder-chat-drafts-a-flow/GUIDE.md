# Builder chat drafts a flow: do it by hand

You need the studio assistant running and model credit. Addresses are from [demo.md](../demo.md#addresses).

## Steps

1. Sign in to the console as `demo-admin-1`. Open `/builder/flows/bd_hours_x` (a name with no draft). Expect "No draft yet" on the canvas and the chat beside it.
2. Press Start chat. Expect "No messages yet".
3. Send: Make a flow called bd_hours_x that greets the caller, answers branch opening hours from the documents, and hands to a person if they ask. Wait until the assistant job says Done.
4. Expect a card "Proposed change to bd_hours_x" under Proposals, with a list of changes and Save as draft.
5. Press Save as draft. Expect "Draft saved.", then the canvas redraws and the label reads "Draft rev" and a number (allow a few seconds). The card moves under "Saved (1)".
6. Look at the bar: Save and Submit. Do not press Submit; it makes a candidate version.

## Reset

None. The draft stays in the studio store (no delete). Names carry a random suffix, so a retake makes a new one.
