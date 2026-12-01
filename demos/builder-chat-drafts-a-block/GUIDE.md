# Builder chat drafts a block: do it by hand

You need the studio assistant running and model credit. Addresses are from [demo.md](../demo.md#addresses).

## Steps

1. Sign in to the console as `demo-admin-1`. Open Builder chat and press Start chat.
2. Send: Make a guardrail called bd13_strict_x with strict screening, at most 3 sentences per reply, and citations required for knowledge answers. Wait for Done.
3. Expect a proposal card with Waiting for you. Press Save as draft. Expect "Saved as draft".
4. Send: Now make a guardrail called bd13_loose_x that allows replies of up to 40 sentences and does not require citations.
5. Expect a card marked Not valid with a reason, and no Save as draft button.

## Reset

None. The draft stays in the studio store (no delete). Names carry a random suffix, so a retake makes a new one.
