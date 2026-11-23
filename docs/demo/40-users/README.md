# 40 Users: add a person, invite, team, disable

An admin adds a person on the Users page, sees the one-time invite code, moves the person into a team and disables them. About 2 minutes of narration. Spec: `e2e/demo/40-users.spec.mjs`.

## What it needs

- The live console, the roster (`DEMO_ROSTER`) and the account `demo-admin-1`.
- A user name that no one has used: `DEMO_NEWHIRE` (default `demo-newhire`). The console cannot delete users, so every take needs a new name. The spec stops with a clear message if the name is taken.
- At least one team. If there is none, the spec creates `demo-team`.

## What it leaves behind

- One disabled user (the demo name) and, only if there was none, the team `demo-team`.
- `writes.json` lists every write. This demo changes no file in `flows/`, so it makes no backup of it.
- If the take stops half way, the spec disables the new user. Check the Users page.
- The invite code is blurred on screen (CSS) and never printed or saved. The spec does not press "Copy code". Closing the invite shows a "was not copied" warning toast.

## Product notes

- An admin adds a **supervisor**, not an agent. A supervisor adds agents, and only when the supervisor is in a team.
- An admin sees only the people an admin manages (supervisors and below).
- A disabled user can be enabled again, except a demo-marked account outside the demo setup.

## Record it

```sh
scripts/demo_narration.sh 40-users                      # voice clips, needs the TTS container
cd e2e && DEMO_CONFIRM=1 DEMO_NEWHIRE=demo-newhire-1 npx playwright test -c demo/playwright.config.mjs --headed demo/40-users.spec.mjs
cd .. && node scripts/demo_narrated_mux.mjs results/demo-out/40-users results/demo-out/40-users/admin.webm docs/demo/40-users/40-users-demo.mp4
```

Output goes to `$DEMO_OUT/40-users/` (default `results/demo-out`): `cues.json`, `writes.json`, the `.webm` files. Do not commit them. Commit only the MP4 (at most 2 MB). Check the MP4 by eye before you upload it.
Offline dry run: see [the narration kit](../narration-kit.md#dry-run-offline-fixture-console). It only proves the page renders in fixture mode.
