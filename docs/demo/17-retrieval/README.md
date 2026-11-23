# Demo 17: retrieval settings (Policies page)

An admin changes how the General help knowledge agent searches, sees a bad value refused, and restores the original. About 1.5 minutes, narrated.

Status: spec and narration written. Not yet recorded.

## What it shows

1. The Policies page: one panel per knowledge specialist (General help, Products and loans).
2. Passages per answer (top-k) changed and saved. The page confirms.
3. The value 9 refused: top-k must be 1 to 6. The page checks before it sends, and the server checks again.
4. After a reload the page shows the last saved value.
5. Products and loans: the citations setting is locked to required.
6. The original value restored.

Plan difference: "Policies" here means retrieval settings. Guard rules are code and are not editable. The narration says so.

## What it needs

- Live stack up, signed in as the demo admin.
- The knowledge service re-reads the settings file on its next request, so no restart.

## What it leaves behind

Nothing, if the take finishes. The spec reads the live top-k first, sets it to 3 (or 4 if it was 3), then writes the original back. The original settings are logged to `$DEMO_OUT/17-retrieval/writes.json` before the first write. If the take dies after the first save, `finally` puts them back over the API. Audit rows for `retrieval.update` stay. The demo never touches `flows/`.

## How to run

```sh
scripts/demo_narration.sh 17-retrieval              # from the repo root: the clips (tts only)
cd e2e
DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/17-retrieval.spec.mjs
```

## How to record

From the repo root:

```sh
node scripts/demo_narrated_mux.mjs results/demo-out/17-retrieval results/demo-out/17-retrieval/admin.webm docs/demo/17-retrieval/17-retrieval-demo.mp4
```

Check the size (under 2 MB). Nothing secret is on screen.

## Not checked offline

The live save and restore. Whether the fixture console renders the page the same as the live one.
