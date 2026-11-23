# Demo 06: confirm, action and the guard

Shows the two steps behind a state change in the flow editor. A confirm step (`freeze_confirm`, tool `request_freeze`) asks for a yes. An action step (`freeze`, call action `freeze_card`) runs the freeze. The check refuses any way to reach the action without a confirmed yes.

## What it shows

1. The confirm step: its action field, and its `yes` connection to the action.
2. The action step: its action field, and the line on its `ok` connection.
3. The guard, unsaved: delete the `timeout` connection of `help`, connect `timeout` to `freeze`. The check says the freeze "changes state and is reachable without a confirmed yes", and Save draft is blocked. Undo twice.
4. A real edit: the line on `unclear` (confirm to card) becomes FREEZE_ASK_AGAIN. Save draft.

## Plan differences

- The plan said "add confirm and action". The editor cannot save an added step yet: it names a step `confirm-1`, and the server accepts only step ids that match `[a-z][a-z0-9_]{0,23}`. The chain is in the seeded starter.
- The plan said the editor shows "changes state, the guard applies". That hint only renders for a field named `tool`. No live step type has one: confirm and action use a plain text field named `action`. The demo shows the check's error instead and does not claim the hint.
- The agent step's tool list is shown read only, so it cannot be edited here.

## Needs

- Console role `demo-admin-1`.
- Narration clips from `scripts/demo_narration.sh` (tts network).
- `DEMO_FLOWS_DIR` pointing at the live stack's `flows/` folder (for the backup).

## Leaves behind

One new Draft version of `demo_studio_flow` (the line change). Flow versions cannot be deleted. When the newest version is not the starter shape, the spec first adds one more Draft with the starter graph. Before any write it copies `flows/` to `results/demo-out/06-flow-confirm/flows-backup/` and logs each write to `writes.json`. No model calls, no bank call: nothing here runs a freeze.

## Run

```sh
scripts/demo_narration.sh 06-flow-confirm
cd e2e && DEMO_CONFIRM=1 DEMO_FLOWS_DIR=<live repo>/flows npx playwright test -c demo/playwright.config.mjs --headed demo/06-flow-confirm.spec.mjs
```

## Record

```sh
node scripts/demo_narrated_mux.mjs results/demo-out/06-flow-confirm results/demo-out/06-flow-confirm/admin.webm docs/demo/06-flow-confirm/06-flow-confirm-demo.mp4
```

Check the MP4 is at most 2 MB, then run `python3 scripts/check_demo_assets.py`.

## Unverified until the first live take

- The guard error was produced offline with the validator for this graph (`action_unconfirmed`). The spec matches "changes state and is reachable without a confirmed yes".
- The walk adds a second message on the same step ("entered from help on timeout"). Both were seen offline. The spec checks only for the guard message.
