# Demo 31: alerts

One agent is signed in but Away, so a caller who asks for a person waits in the queue. Past the queue target the Alerts page shows a Long wait alert, and Open call goes to the call.

Role: supervisor (demo-sup-1), staff (demo-agent-1) and a caller chat. About 1 to 2 minutes of narration. The spec is `e2e/demo/31-alerts.spec.mjs` and the lines are in `narration.json`.

## Needs

- demo-agent-1 signed out elsewhere, nobody else Ready, and no other open alert.
- Human handoff on (ESCALATION_HUMANS=1) and the default queue (target 30 s, maximum wait 180 s).

## Leaves behind

- One ended chat (one or two model calls spent), an audit row for the call detail, and the agent Offline.

The spec backs up `flows/` and writes `writes.json` into `$DEMO_OUT/31-alerts/` before any write. It writes no flow.

## Differences from the plan

- If nobody is signed in at all, the call is not queued: the assistant says no one is free and no alert appears. That is why the agent is Away, not Offline.
- The Alerts list is fixed when the page loads. A later alert waits behind a "N new alerts, Show" button, and the spec presses it.
- The alert exists only between the target and the maximum wait, while the call is queued.
- Not seen working yet: the assistant must hand the chat over from the "Talk to a person" topic.

## Run

```sh
scripts/demo_narration.sh 31-alerts
cd e2e && DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/31-alerts.spec.mjs
```

The spec refuses without `DEMO_CONFIRM=1` and prints no secret. Sign-in uses the roster (`DEMO_ROSTER`).

## Record

```sh
node scripts/demo_narrated_mux.mjs $DEMO_OUT/31-alerts $DEMO_OUT/31-alerts/supervisor.webm docs/demo/31-alerts/31-alerts-demo.mp4
```

Check the size (at most 2 MB), then check frames at 1 fps before you commit the MP4.
