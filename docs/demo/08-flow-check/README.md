# Demo 08: live validation in the editor

Shows the flow editor checking a flow as you edit it. A connection is deleted, the editor counts the problem and blocks Save draft, the step shows its own error, and Undo clears it. Nothing is saved.

## What it shows

1. The newest version of `demo_studio_flow` with "No errors".
2. Select the `help` step and delete its `timeout` connection.
3. The problem count in the toolbar ("1 problem" or more) and "Fix N errors before saving.", and the error on the step.
4. Undo. "No errors" and "No changes to save." return.

## Needs

- Console role `demo-admin-1`.
- The flow `demo_studio_flow` with a `help` step that has a `timeout` connection. The starter has one, and so does every later edit of the demos 05 to 07.
- If the flow does not exist, the spec seeds the starter by API first (see "Leaves behind").

## Leaves behind

Nothing, when the flow exists. If it does not, one new draft: `demo_studio_flow` v001. Before any write the spec copies `flows/` to `results/demo-out/08-flow-check/flows-backup/` and logs the write to `writes.json`. Set `DEMO_FLOWS_DIR` to the live stack's `flows/` folder when you run from a worktree.

## Run

```sh
scripts/demo_narration.sh 08-flow-check
cd e2e && DEMO_CONFIRM=1 DEMO_FLOWS_DIR=<live repo>/flows npx playwright test -c demo/playwright.config.mjs --headed demo/08-flow-check.spec.mjs
```

## Record

```sh
node scripts/demo_narrated_mux.mjs results/demo-out/08-flow-check results/demo-out/08-flow-check/admin.webm docs/demo/08-flow-check/08-flow-check-demo.mp4
```

Check the MP4 is at most 2 MB, then run `python3 scripts/check_demo_assets.py`.
