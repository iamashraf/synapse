# Demo 32: team

The Team page counts the supervisor's own team by state. One agent goes Ready, Away (Break) and Offline on the desk, and the counts move.

Role: supervisor (demo-sup-1) and staff (demo-agent-1). About 1 to 2 minutes of narration. The spec is `e2e/demo/32-team.spec.mjs` and the lines are in `narration.json`.

## Needs

- demo-agent-1 signed out of the desk elsewhere (as demo 03). Supervisor and agent are both in Team Alpha: a supervisor sees only their own team.

## Leaves behind

- Presence only: the agent ends Offline. No call, no model spend.

The spec backs up `flows/` and writes `writes.json` into `$DEMO_OUT/32-team/` before any write. It writes no flow.

## Differences from the plan

- The metrics tiles of the Team page have no data in this build (the server sends an empty metrics object), so the demo does not show them.

## Run

```sh
scripts/demo_narration.sh 32-team
cd e2e && DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/32-team.spec.mjs
```

The spec refuses without `DEMO_CONFIRM=1` and prints no secret. Sign-in uses the roster (`DEMO_ROSTER`).

## Record

```sh
node scripts/demo_narrated_mux.mjs $DEMO_OUT/32-team $DEMO_OUT/32-team/supervisor.webm docs/demo/32-team/32-team-demo.mp4
```

Check the size (at most 2 MB), then check frames at 1 fps before you commit the MP4.
