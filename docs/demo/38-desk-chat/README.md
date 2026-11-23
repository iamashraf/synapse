# Demo 38: chat offer to wrap-up

A caller presses "Talk to a person" in the chat. The assistant hands the chat over. The staff member sees the offer (why, trigger, summary), accepts, replies, ends the chat and saves a wrap-up. The narrated video is the staff desk. The caller page is recorded as `caller.webm` and is not narrated.

## What it needs

- The live stack up with human handoff on, queue `general` open.
- `demo-agent-1` signed out elsewhere, and no other agent Ready, so the offer comes to this desk.
- The model: 1 to 2 calls. Book it in the demo spend ledger.
- Unverified until a live run: that the main line hands a chat over after the topic button. If no offer arrives in 60 s the spec sends one more request from the caller.

## What it leaves behind

- One finished test chat, one wrap-up (Resolved), the staff user Offline. Logged in `writes.json`. Nothing in `flows/`.
- If the take fails the spec ends the caller chat, ends any call, saves the wrap-up as resolved, then sets the staff user Offline.

## Run it

The spec refuses without `DEMO_CONFIRM=1`. It prints no secret. Sign-in uses the roster (`DEMO_ROSTER`, default `secrets/demo-roster.md`). Run one take at a time, never while the sibling project peer is busy.

```sh
# 1. narration clips (tts only)
scripts/demo_narration.sh 38-desk-chat
# 2. the take (headed, from e2e/)
cd e2e && DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/38-desk-chat.spec.mjs
```

## Record it

```sh
node scripts/demo_narrated_mux.mjs results/demo-out/38-desk-chat results/demo-out/38-desk-chat/agent.webm docs/demo/38-desk-chat/38-desk-chat-demo.mp4
```

The narrated video is `agent.webm`, the staff desk. Output files stay in `results/demo-out/38-desk-chat/` (`cues.json`, `writes.json`, videos). Commit only the MP4 (at most 2 MB). Check frames at 1 fps before you commit. Rules: [the demo rules](../README.md).

## Offline checks

```sh
cd e2e && npx playwright test -c demo/playwright.config.mjs --list
# fixture console (no backend): cd synapse/console/web && VITE_FIXTURES=1 npx vite --host 127.0.0.1 --port 5174
DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test -c demo/playwright.config.mjs demo/38-desk-chat.spec.mjs
```
