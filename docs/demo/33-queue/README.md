# Demo 33: queue

One agent is Away, so a caller who asks for a person stays queued. The Queue page shows the counts, the waiting row and the agents. The Team page shows the queue target next to the oldest wait.

Role: supervisor (demo-sup-1), staff (demo-agent-1) and a caller chat. About 1 to 2 minutes of narration. The spec is `e2e/demo/33-queue.spec.mjs` and the lines are in `narration.json`.

## Needs

- demo-agent-1 signed out elsewhere, nobody else Ready.
- Human handoff on (ESCALATION_HUMANS=1).

## Leaves behind

- One ended chat (one or two model calls spent). The agent ends Offline.

The spec backs up `flows/` and writes `writes.json` into `$DEMO_OUT/33-queue/` before any write. It writes no flow.

## Differences from the plan

- The Queue page has no target. Its "Over limit" pill uses the 180 s maximum wait, so the target comparison is on the Team page.
- Not seen working yet: the assistant must hand the chat over from the "Talk to a person" topic.

## Run

```sh
scripts/demo_narration.sh 33-queue
cd e2e && DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/33-queue.spec.mjs
```

The spec refuses without `DEMO_CONFIRM=1` and prints no secret. Sign-in uses the roster (`DEMO_ROSTER`).

## Record

```sh
node scripts/demo_narrated_mux.mjs $DEMO_OUT/33-queue $DEMO_OUT/33-queue/supervisor.webm docs/demo/33-queue/33-queue-demo.mp4
```

Check the size (at most 2 MB), then check frames at 1 fps before you commit the MP4.
