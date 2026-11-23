# Demo 12: change a phone number's version and roll back

Shows the Phone numbers page. One number is pointed at an earlier version of its flow (a roll back) and then put back. The spec always ends with the number on its original version.

## What it shows

1. The Runs column: the flow and version each number runs.
2. The Change version dialog: flow, version with state, and what will change.
3. A roll back to an earlier version, confirmed. The row and the "updated" toast change.
4. The same dialog puts the original version back.

The spec reads the live lines and flows at run time. It takes a public line whose flow has another published or retired version. It prefers the line `balance`, or the one named in `DEMO_LINE`. Nothing is hard-coded.

## Needs

- Console user `demo-admin-sup` (admin and supervisor). The plain admin lacks `calls.read` and the page shows "Not available".
- A public line whose flow has a second published or retired version.
- Narration clips from `scripts/demo_narration.sh` (tts network).
- No test call in progress on that line.

## Leaves behind

Nothing lasting. Two binds are recorded in the flow audit log (to the other version, and back). The `finally` block restores the original binding by API and checks it against `GET /api/lines`. Before the first write the spec copies `flows/` to `results/demo-out/12-line-bind/flows-backup/` and logs each write to `writes.json`.

New calls on the line use the other version for the minutes the demo runs. Calls already in progress keep their pinned version.

## Run

```sh
scripts/demo_narration.sh 12-line-bind
cd e2e && DEMO_CONFIRM=1 DEMO_FLOWS_DIR=<live repo>/flows npx playwright test -c demo/playwright.config.mjs --headed demo/12-line-bind.spec.mjs
```

## Record

```sh
node scripts/demo_narrated_mux.mjs results/demo-out/12-line-bind results/demo-out/12-line-bind/admin.webm docs/demo/12-line-bind/12-line-bind-demo.mp4
```

Check the MP4 is at most 2 MB, then run `python3 scripts/check_demo_assets.py`. Do not show the full phone numbers in a recording you publish if they are real: the demo numbers are fictional.
