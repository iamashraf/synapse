# Demo 30: monitor

A caller phones the Talk to a person line and a staff member takes the call. The supervisor opens the call from the wall, listens in, then whispers to the agent and presses Talk.

Role: supervisor (demo-sup-1), staff (demo-agent-1) and a caller. About 1 to 2 minutes of narration. The spec is `e2e/demo/30-monitor.spec.mjs` and the lines are in `narration.json`.

## Needs

- Same as demo 03: demo-agent-1 signed out elsewhere and no other agent Ready. Staff and the supervisor are both in Team Alpha.
- The caller WAVs of demo 03: `DEMO_SET=person PKI_DIR=<repo>/.pki/live/agent-client scripts/demo_caller_wavs.sh results/demo-out/wav-person`.
- Human handoff on (ESCALATION_HUMANS=1).

## Leaves behind

- One ended voice call with a wrap-up (one or two model calls spent). The agent ends Offline. Listen, whisper and the detail page are audited.

The spec backs up `flows/` and writes `writes.json` into `$DEMO_OUT/30-monitor/` before any write. It writes no flow.

## Differences from the plan

- Not seen working yet: the supervisor browser joining the call audio. Run it once without recording.
- The video is the supervisor screen and the narrator. No call audio is mixed, because the supervisor page has no mixer.
- The spec asserts the desk banner "A supervisor is whispering to you", but the narration does not claim it, because the supervisor recording does not show it.

## Run

```sh
scripts/demo_narration.sh 30-monitor
cd e2e && DEMO_CONFIRM=1 DEMO_WAVS=../results/demo-out/wav-person npx playwright test -c demo/playwright.config.mjs --headed demo/30-monitor.spec.mjs
```

The spec refuses without `DEMO_CONFIRM=1` and prints no secret. Sign-in uses the roster (`DEMO_ROSTER`).

## Record

```sh
node scripts/demo_narrated_mux.mjs $DEMO_OUT/30-monitor $DEMO_OUT/30-monitor/supervisor.webm docs/demo/30-monitor/30-monitor-demo.mp4
```

Check the size (at most 2 MB), then check frames at 1 fps before you commit the MP4.
