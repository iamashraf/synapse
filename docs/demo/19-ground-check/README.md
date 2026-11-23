# Demo 19-ground-check

Status: offline checked only (spec lists, runs against the fixture console). Not yet recorded live.

The ground check on the Tools page reads a proposed tool against short policy text. The demo shows a failing check with its reason, then a passing check. It shows that nothing is activated and that a pass is not an approval. The demo uses the fixed name `demo_branch_lookup`, which need not exist.

## What it needs

Admin sign-in (`demo-admin-1`) with `tools.draft`. No seed.

## What it leaves behind

Two audit rows (`tools.ground_check`). No tool is created or moved, and the spec checks the tool list is the same before and after. It writes no flow, so `flows/` needs no backup. `writes.json` logs both checks.

## Run it

Live stack up. The spec refuses without `DEMO_CONFIRM=1`. It prints no secret. Sign-in uses the roster (`DEMO_ROSTER`).

```sh
# 1. narration clips (tts only, no stack changes)
scripts/demo_narration.sh 19-ground-check
# 2. the take (headed, from e2e/)
cd e2e && DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/19-ground-check.spec.mjs
# 3. mix the voice and mux one MP4 (at most 2 MB)
node scripts/demo_narrated_mux.mjs $DEMO_OUT/19-ground-check $DEMO_OUT/19-ground-check/admin.webm docs/demo/19-ground-check/19-ground-check-demo.mp4
```

Offline dry run: see [the narration kit](../narration-kit.md#dry-run-offline-fixture-console). Output goes to `$DEMO_OUT/19-ground-check/` (video, `cues.json`, `writes.json`). Commit only the MP4.

Not shown: the audit rows themselves (the audit log is a supervisor page). The narration says only what the Tools page shows.
