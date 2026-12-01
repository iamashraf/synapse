# Reject a draft: do it by hand

Use a flow whose newest version is a draft. The spec seeds the throwaway flow `bd03_reject` by API to have one. Addresses are from [demo.md](../demo.md#addresses).

## Steps

1. Open http://127.0.0.1:8900/ and sign in with the admin login from `secrets/demo-roster.md`. Open Flows.
2. Press Show versions of the flow, then Open on its newest version (state Draft).
3. Press Reject. Expect the dialog "Reject <flow> vN?" and the words "is marked Rejected and cannot be published or bound to a phone number".
4. Press Reject with the Reason empty. Expect "Say why."
5. Type a reason and press Reject. Expect the state Rejected, and no Reject or Publish button.
6. Open the Versions tab. Expect the version listed as Rejected.
7. To read the reason: `python -m synapse.flow audit` from the repo root shows it on the `reject` row.

## Reset

A rejected version cannot be restored. Seed or save a new draft to repeat.
