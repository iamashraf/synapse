# Demo 34: quality

The Quality list, one review page and a saved human score of five items. The review page says no AI verdict exists.

Role: supervisor (demo-sup-1). About 1 to 2 minutes of narration. The spec is `e2e/demo/34-quality.spec.mjs` and the lines are in `narration.json`.

## Needs

- At least one unreviewed ended call. Run demo 01 or 02 first.

## Leaves behind

- One score row on the first unreviewed call (there is no delete), plus audit rows for the list and the review. No call, no model spend.

The spec backs up `flows/` and writes `writes.json` into `$DEMO_OUT/34-quality/` before any write. It writes no flow.

## Differences from the plan

- The score is fixed neutral text. Nobody types card numbers or PINs.

## Run

```sh
scripts/demo_narration.sh 34-quality
cd e2e && DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/34-quality.spec.mjs
```

The spec refuses without `DEMO_CONFIRM=1` and prints no secret. Sign-in uses the roster (`DEMO_ROSTER`).

## Record

```sh
node scripts/demo_narrated_mux.mjs $DEMO_OUT/34-quality $DEMO_OUT/34-quality/supervisor.webm docs/demo/34-quality/34-quality-demo.mp4
```

Check the size (at most 2 MB), then check frames at 1 fps before you commit the MP4.
