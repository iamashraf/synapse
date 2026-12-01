# Tool ground check: do it by hand

One browser window, signed in as an admin. Addresses are from [demo.md](../demo.md#addresses).

## Steps

1. Open http://127.0.0.1:8900/ and sign in with the admin login from `secrets/demo-roster.md`. Open Tools.
2. Find the panel Ground check. Leave Kind on Tool.
3. In Name, type `demo_branch_lookup`. In Policy text, type `deny tool demo_branch_lookup`.
4. Press Run ground check. Expect "Failed" and "the policy denies this tool".
5. Change the policy text to `deny tool order_status`. Press Run ground check. Expect "Passed" and "Nothing was activated. A pass is not an approval."
6. Read "Actions in this session". Expect "ground check failed" and "ground check passed".
7. Look at the tool list. Expect no change.

## Reset

Nothing to reset. The two audit rows stay.
