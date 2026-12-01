# One console, four roles: do it by hand

These steps repeat the demo without the spec. Addresses are from [demo.md](../demo.md#addresses); logins are in `secrets/demo-roster.md`.

## Steps

1. Open http://127.0.0.1:8900/ and sign in as `demo-agent-1`. Expect the Main nav to list Desk, My calls and Approvals only.
2. Open `/flows`. Expect "Not available", the role it needs, and "You are signed in as an agent."
3. Sign out. Sign in as `demo-sup-1`. Expect the Floor as home, and nav entries Team, Queue and agents, Alerts, Quality.
4. Open `/tools`. Expect "Not available".
5. Sign out. Sign in as a flow designer (an admin adds one on Users or by `POST /api/users` with roles `["flow_designer"]`). Expect Workflows as home. Open `/users`. Expect "Not available".
6. Sign out. Sign in as `demo-admin-1`. Expect the Overview as home with Flows, Lines, Policies, Tools, Users.
7. Open `/wall`. Expect "Not available".
8. Sign out. Sign in as `demo-admin-sup`. Expect the nav to hold both the Floor pages and the admin pages.

## Reset

Five sign-ins (each is an audit row). One made-up flow designer `one-console-xxxxxx`, created by `demo-admin-1`, activated off camera and disabled by the spec at the end. Users are never deleted, so the row stays.
