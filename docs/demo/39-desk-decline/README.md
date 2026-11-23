# Demo 39: decline an offer

Same start as demo 38, but the staff member presses Decline. The offer leaves the desk and the desk says no one is waiting. The status stays Ready.

## What it needs

- The same as demo 38: live stack with human handoff, `demo-agent-1` signed out elsewhere, no other agent Ready, 1 to 2 model calls.
- Unverified until a live run: that the main line hands a chat over after the topic button.

## What it leaves behind

- One declined offer and one test chat. The spec ends the chat from the caller side, and sets the staff user Offline. Logged in `writes.json`. Nothing in `flows/`.

## Run it

The spec refuses without `DEMO_CONFIRM=1`. It prints no secret. Sign-in uses the roster (`DEMO_ROSTER`, default `secrets/demo-roster.md`). Run one take at a time, never while the sibling project peer is busy.

```sh
# 1. narration clips (tts only)
scripts/demo_narration.sh 39-desk-decline
# 2. the take (headed, from e2e/)
cd e2e && DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/39-desk-decline.spec.mjs
```

## Record it

```sh
node scripts/demo_narrated_mux.mjs results/demo-out/39-desk-decline results/demo-out/39-desk-decline/agent.webm docs/demo/39-desk-decline/39-desk-decline-demo.mp4
```

The narrated video is `agent.webm`, the staff desk. Output files stay in `results/demo-out/39-desk-decline/` (`cues.json`, `writes.json`, videos). Commit only the MP4 (at most 2 MB). Check frames at 1 fps before you commit. Rules: [the demo rules](../README.md).

## Offline checks

```sh
cd e2e && npx playwright test -c demo/playwright.config.mjs --list
# fixture console (no backend): cd synapse/console/web && VITE_FIXTURES=1 npx vite --host 127.0.0.1 --port 5174
DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test -c demo/playwright.config.mjs demo/39-desk-decline.spec.mjs
```
