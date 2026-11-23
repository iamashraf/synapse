# Demo 29: call cost

The LLM cost panel on an ended call, then the LLM cost page with the period selector. Read only.

Role: supervisor (demo-sup-1). About 1 to 2 minutes of narration. The spec is `e2e/demo/29-call-cost.spec.mjs` and the lines are in `narration.json`.

## Needs

- An ended call with a cost record. Run demo 01 or 02 first, or set DEMO_CALL_ID.

## Leaves behind

- Audit rows: the detail page reads the call's actions, and every such read is logged. No call, no model spend.

The spec backs up `flows/` and writes `writes.json` into `$DEMO_OUT/29-call-cost/` before any write. It writes no flow.

## Differences from the plan

- The plan says "admin overview". The route needs cost.read, which the supervisor role has.

## Run

```sh
scripts/demo_narration.sh 29-call-cost
cd e2e && DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/29-call-cost.spec.mjs
```

The spec refuses without `DEMO_CONFIRM=1` and prints no secret. Sign-in uses the roster (`DEMO_ROSTER`).

## Record

```sh
node scripts/demo_narrated_mux.mjs $DEMO_OUT/29-call-cost $DEMO_OUT/29-call-cost/supervisor.webm docs/demo/29-call-cost/29-call-cost-demo.mp4
```

Check the size (at most 2 MB), then check frames at 1 fps before you commit the MP4.
