# Users and invites: do it by hand

These steps repeat the demo without the spec. Addresses are from [demo.md](../demo.md#addresses); logins are in `secrets/demo-roster.md`.

## Steps

1. As `demo-admin-1`, open Users. Press Add user. Type a username (lower case, 3 to 32 characters), pick the role Supervisor and press Create user.
2. Expect the invite dialog with the code. Press Copy code, then Done. Expect the new row marked Invited.
3. On the new row press Assign team and move them to Team Alpha.
4. In a second window open `/activate`. Enter the username and the code. Choose a password that passes the rules, repeat it, press Activate account. Expect "Your account is ready".
5. Go to sign in and sign in as the new supervisor. Open Users. Expect "You see and manage the agents of your team."
6. Press Add agent, type a username, Create user. Copy the code, press Done. Expect a row marked Invited.
7. Press Disable on that row. Expect "Their history stays." Confirm. Expect the toast "... is disabled." and the row marked Disabled.

## Reset

Two users with made-up names `users-and-in-xxxxxx` and `users-agent-xxxxxx`: the supervisor is disabled by the spec at the end (off camera), the agent ends Disabled. Users are never deleted, so both rows stay for good. A team assignment. Each fresh run uses new names, so a retake needs no cleanup.
