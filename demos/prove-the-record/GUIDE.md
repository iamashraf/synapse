# Prove the record, by hand

These steps erase a demo customer and prove it on record: the erase is in the Audit log, and the signed tool-call chain verifies. They also show that a staff account without the superuser role cannot erase.

The erase cannot be undone. Use a demo customer only (`C2001` to `C2003`) and reseed afterwards.

## Before you start

- The demo stack is up. The console is at http://127.0.0.1:8900/ (from `demos/demo.md`, Addresses).
- Logins come from `secrets/demo-roster.md`. Use the roles named below; never paste a password into a chat or a doc.
- The superuser login is the owner's. Only the owner signs in with it.
- Verify chain needs at least one connector tool call on the chain. If Verify chain reads "empty", or no `tools.call` row has `tool_ok`, run step 0.

## Steps

0. **Only if the chain is empty, or Audit log filtered to `tools.call` shows no `tool_ok` row.** As an admin, on Tools, find a tool on connector `demo_crm` in canary (or have a second admin approve and start canary on one). Open http://help.localhost:8901/, choose Chat, and type: "Please use the branch_lookup tool to look up branch code ABC." Expect the assistant to answer with a branch. A tool in canary is offered only to the calls its share covers, so set the share for this one chat and put it back after (see README, Chain setup).
1. Sign in to the console as `demo-admin-sup` (supervisor and admin). Open http://127.0.0.1:8900/admin/privacy by typing the address. Expect "Not available" and a line that the page needs a superuser.
2. Sign out. The owner signs in as the superuser. Expect a Privacy link in the main menu.
3. Open Privacy. In Customer id, type `C2002`. Press Erase customer. Expect a dialog: "Memory, voiceprint and consent are deleted. This cannot be undone."
4. Expect Erase for good to be locked. Type `C2002` again in "Type the customer id again". Expect the button to unlock.
5. Press Erase for good. Expect "Erased." and "C**02 is erased.". The full id is not shown.
6. Open Audit log. Expect a row `erasure.run`, outcome success, for `C**02`.
7. Press Verify chain. Expect "Chain verified.".
8. In the filters, type `tools.call` in Action and press Apply filters. Expect at least one row with `tool_ok`.

## Reset

1. The owner erases `C2001` to `C2003` on Privacy if they hold memory from other runs (step 0 of the reseed doc).
2. Reseed from the repo root: `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh`. See [reseed-demo-callers.md](../reseed-demo-callers.md).
3. Wait one hour before a demo that needs memory for that customer: an erase blocks new memory for one hour.
4. If you raised a tool's canary share in step 0, set it back on Tools, then that tool's Details.

Audit rows and chain rows stay for good. That is the point of the record.
