# Demo 07: send a timeout to a person

Shows how a failure route to a person is built in the flow editor. The AI step `help` loses its `timeout` connection to the end step and gets a new one to the Hand to a person step `human`. The draft is saved as a new version.

## What it shows

1. The Hand to a person step: it names a queue (`general`).
2. Delete the `timeout` connection of `help`. The check counts a problem.
3. Steps list, Connect: target `human`, event `timeout`.
4. "No errors", Save draft.

## Plan difference

The plan said "add escalate on an error event". The editor cannot save an added step yet: it names the step `escalate-1`, and the server accepts only step ids that match `[a-z][a-z0-9_]{0,23}`. The `human` step is already in the seeded starter, and the demo re-points an edge to it. Valid failure sources for a person are an AI step's `timeout` or `max_turns` and an action step's `error` or `refused`. A confirm step's `failed` event cannot go to a person (the check refuses it).

## Needs

- Console role `demo-admin-1`.
- Narration clips from `scripts/demo_narration.sh` (tts network).
- `DEMO_FLOWS_DIR` pointing at the live stack's `flows/` folder (for the backup).

## Leaves behind

One new Draft version of `demo_studio_flow`. Flow versions cannot be deleted. When the newest version is not the starter shape, the spec first adds one more Draft with the starter graph. Before any write it copies `flows/` to `results/demo-out/07-flow-escalate/flows-backup/` and logs each write to `writes.json`. No model calls.

A hand-off to a person works at run time only when human handoff is on for the stack (`ESCALATION_HUMANS=1`). The editor and the check accept the step either way. The demo does not publish the draft.

## Run

```sh
scripts/demo_narration.sh 07-flow-escalate
cd e2e && DEMO_CONFIRM=1 DEMO_FLOWS_DIR=<live repo>/flows npx playwright test -c demo/playwright.config.mjs --headed demo/07-flow-escalate.spec.mjs
```

## Record

```sh
node scripts/demo_narrated_mux.mjs results/demo-out/07-flow-escalate results/demo-out/07-flow-escalate/admin.webm docs/demo/07-flow-escalate/07-flow-escalate-demo.mp4
```

Check the MP4 is at most 2 MB, then run `python3 scripts/check_demo_assets.py`.
