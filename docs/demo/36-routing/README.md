# Demo 36: routing

The Call routing panel on Settings. The demo switches the routing mode after a confirm, then switches it back.

Role: admin and supervisor (demo-admin-sup). About 1 to 2 minutes of narration. The spec is `e2e/demo/36-routing.spec.mjs` and the lines are in `narration.json`.

## Needs

- No person call in flight. The change applies to the next call handed to staff.

## Leaves behind

- Two audited routing writes, and the mode as it was. The `finally` block restores it by API if the page failed half way.

The spec backs up `flows/` and writes `writes.json` into `$DEMO_OUT/36-routing/` before any write. It writes no flow.

## Differences from the plan

- The plain supervisor has no Settings link in its nav, so the demo uses demo-admin-sup. Settings is open to any signed-in user by URL.
- The UI says Round robin offers to the next free agent in turn. The engine comment calls mode 0 the idle-longest pick. The narration repeats the UI text.
- The console has no routing rules editor. The demo switches the mode only.

## Run

```sh
scripts/demo_narration.sh 36-routing
cd e2e && DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/36-routing.spec.mjs
```

The spec refuses without `DEMO_CONFIRM=1` and prints no secret. Sign-in uses the roster (`DEMO_ROSTER`).

## Record

```sh
node scripts/demo_narrated_mux.mjs $DEMO_OUT/36-routing $DEMO_OUT/36-routing/admin.webm docs/demo/36-routing/36-routing-demo.mp4
```

Check the size (at most 2 MB), then check frames at 1 fps before you commit the MP4.
