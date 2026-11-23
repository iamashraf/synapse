# Demo 21-connectors

Status: offline checked only (spec lists, runs against the fixture console). Not yet recorded live.

The connector registry on the Tools page (name, host, port). The demo then asks to add a host and shows the refusal: only the owner registers connectors, from the shell. The request is audited. It uses the fixed throwaway name `demo_host` and the host `example.invalid`.

## What it needs

Admin sign-in (`demo-admin-1`). At least one connector in the owner's file (the spec waits for the table, so it fails with none). Check `/api/connectors` lists one before the take.

## What it leaves behind

One audit row (`connectors.add`, refused). Nothing is added to the registry. `writes.json` logs the request. `flows/` is not touched.

## Run it

Live stack up. The spec refuses without `DEMO_CONFIRM=1`. It prints no secret. Sign-in uses the roster (`DEMO_ROSTER`).

```sh
# 1. narration clips (tts only, no stack changes)
scripts/demo_narration.sh 21-connectors
# 2. the take (headed, from e2e/)
cd e2e && DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/21-connectors.spec.mjs
# 3. mix the voice and mux one MP4 (at most 2 MB)
node scripts/demo_narrated_mux.mjs $DEMO_OUT/21-connectors $DEMO_OUT/21-connectors/admin.webm docs/demo/21-connectors/21-connectors-demo.mp4
```

Offline dry run: see [the narration kit](../narration-kit.md#dry-run-offline-fixture-console). Output goes to `$DEMO_OUT/21-connectors/` (video, `cues.json`, `writes.json`). Commit only the MP4.

Host names: the spec blurs the Host column before the first frame. The refusal banner may show a request Reference id (not a secret). The coordinator still checks frames at 1 fps and may add an opaque `drawbox` at encode.
