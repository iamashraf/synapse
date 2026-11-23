# Demo 37: desk status

A staff member sets the status on the agent desk: Ready, Away with a reason, then Offline. The desk shows what each status means for offers. No call and no model spend.

## What it needs

- The live console with `demo-agent-1` (role agent) signed out of the desk elsewhere.
- Nothing else: no caller, no flow, no tool.

## What it leaves behind

- The staff user ends Offline. Each status change is logged in `writes.json`. Nothing in `flows/`.

## Run it

The spec refuses without `DEMO_CONFIRM=1`. It prints no secret. Sign-in uses the roster (`DEMO_ROSTER`, default `secrets/demo-roster.md`). Run one take at a time, never while the sibling project peer is busy.

```sh
# 1. narration clips (tts only)
scripts/demo_narration.sh 37-desk-status
# 2. the take (headed, from e2e/)
cd e2e && DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/37-desk-status.spec.mjs
```

## Record it

```sh
node scripts/demo_narrated_mux.mjs results/demo-out/37-desk-status results/demo-out/37-desk-status/agent.webm docs/demo/37-desk-status/37-desk-status-demo.mp4
```

The narrated video is `agent.webm`, the staff desk. Output files stay in `results/demo-out/37-desk-status/` (`cues.json`, `writes.json`, videos). Commit only the MP4 (at most 2 MB). Check frames at 1 fps before you commit. Rules: [the demo rules](../README.md).

## Offline checks

```sh
cd e2e && npx playwright test -c demo/playwright.config.mjs --list
# fixture console (no backend): cd synapse/console/web && VITE_FIXTURES=1 npx vite --host 127.0.0.1 --port 5174
DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test -c demo/playwright.config.mjs demo/37-desk-status.spec.mjs
```
