# Demo 23-agents

Status: offline checked only (spec lists, runs against the fixture console). Not yet recorded live.

The read-only Specialist agents page: one card per agent with its id, prompt version and the tools it may use. Tools that change data carry a "Changes data" tag. The page cannot create or edit agents, and the narration does not imply it can.

## What it needs

Admin sign-in (`demo-admin-1`). No seed. At least one tool must carry the tag (the spec asserts it).

## What it leaves behind

Nothing. Reads only.

## Run it

Live stack up. The spec refuses without `DEMO_CONFIRM=1`. It prints no secret. Sign-in uses the roster (`DEMO_ROSTER`).

```sh
# 1. narration clips (tts only, no stack changes)
scripts/demo_narration.sh 23-agents
# 2. the take (headed, from e2e/)
cd e2e && DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/23-agents.spec.mjs
# 3. mix the voice and mux one MP4 (at most 2 MB)
node scripts/demo_narrated_mux.mjs $DEMO_OUT/23-agents $DEMO_OUT/23-agents/admin.webm docs/demo/23-agents/23-agents-demo.mp4
```

Offline dry run: see [the narration kit](../narration-kit.md#dry-run-offline-fixture-console). Output goes to `$DEMO_OUT/23-agents/` (video, `cues.json`, `writes.json`). Commit only the MP4.

