# Demo 28: call actions

The Account actions panel of an ended lost-card call: freeze read back, caller confirmed, card frozen. Read only.

Role: supervisor (demo-sup-1). About 1 to 2 minutes of narration. The spec is `e2e/demo/28-call-actions.spec.mjs` and the lines are in `narration.json`.

## Needs

- An ended call on the main or lost_card line with a done card freeze. Run demo 01 or 02 first, or set DEMO_CALL_ID. Reseed before 01 or 02, not before this demo.

## Leaves behind

- Audit rows: every read of a call's actions is logged. The spec checks at most 6 candidate calls.

The spec backs up `flows/` and writes `writes.json` into `$DEMO_OUT/28-call-actions/` before any write. It writes no flow.

## Differences from the plan

- The panel shows the time, the action and the outcome only.

## Run

```sh
scripts/demo_narration.sh 28-call-actions
cd e2e && DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/28-call-actions.spec.mjs
```

The spec refuses without `DEMO_CONFIRM=1` and prints no secret. Sign-in uses the roster (`DEMO_ROSTER`).

## Record

```sh
node scripts/demo_narrated_mux.mjs $DEMO_OUT/28-call-actions $DEMO_OUT/28-call-actions/supervisor.webm docs/demo/28-call-actions/28-call-actions-demo.mp4
```

Check the size (at most 2 MB), then check frames at 1 fps before you commit the MP4.
