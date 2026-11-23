# Demo 27: call detail

The detail page of an ended call: the Call ended banner, the facts, the flow, the path and the transcript. Read only.

Role: supervisor (demo-sup-1). About 1 to 2 minutes of narration. The spec is `e2e/demo/27-call-detail.spec.mjs` and the lines are in `narration.json`.

## Needs

- An ended call with a path and a transcript. Run demo 01 or 02 first, or set DEMO_CALL_ID.

## Leaves behind

- Audit rows: the detail page reads the call's actions, and every such read is logged. No call, no model spend.

The spec backs up `flows/` and writes `writes.json` into `$DEMO_OUT/27-call-detail/` before any write. It writes no flow.

## Differences from the plan

- The wall lists live calls only, so the spec opens /wall/<id> as its first page, with a page load.

## Run

```sh
scripts/demo_narration.sh 27-call-detail
cd e2e && DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/27-call-detail.spec.mjs
```

The spec refuses without `DEMO_CONFIRM=1` and prints no secret. Sign-in uses the roster (`DEMO_ROSTER`).

## Record

```sh
node scripts/demo_narrated_mux.mjs $DEMO_OUT/27-call-detail $DEMO_OUT/27-call-detail/supervisor.webm docs/demo/27-call-detail/27-call-detail-demo.mp4
```

Check the size (at most 2 MB), then check frames at 1 fps before you commit the MP4.
