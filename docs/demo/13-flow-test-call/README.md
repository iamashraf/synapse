# Demo 13: test a new workflow in a chat

Shows how to try a new flow before callers get it. A phone number is pointed at the published demo flow, a test chat runs on it in the Caller simulator, and the chat's path through the flow is read on the Live wall. The number is then put back.

## What it shows

1. Phone numbers: Change version, pick `demo_studio_flow`, confirm.
2. Caller simulator: Chat with us, the same number (the list shows which flow answers it), one question.
3. End chat. Live wall: the chat with its line, flow and step. The call detail shows the path.
4. Phone numbers: the number goes back to the flow it ran before.

The assistant's answer is not narrated, because the model's words differ from run to run. The captions and narration describe the screen.

## Needs

- Console user `demo-admin-sup` (admin and supervisor).
- A published `demo_studio_flow`: run demo 10 first. The spec stops with a clear message when there is none.
- A public line, `DEMO_LINE` (default `general`, whose usual flow is `general_line`).
- The model service up (the first AI step answers one question).
- `DEMO_FLOWS_DIR` pointing at the live stack's `flows/` folder (for the backup).
- No other test call in progress on that line.

## Leaves behind

- One test chat on the live stack (it stays in the call records and on the wall).
- The line ends where it started. Two binds are in the flow audit log. The `finally` block restores the original binding by API and checks it against `GET /api/lines`.
- One model reply. Book it in the demo spend ledger.
- Before the first write the spec copies `flows/` to `results/demo-out/13-flow-test-call/flows-backup/` and logs each write to `writes.json`.

New calls on the line use the demo flow for the minutes the demo runs. Calls already in progress keep their pinned version.

## Run

```sh
scripts/demo_narration.sh 13-flow-test-call
cd e2e && DEMO_CONFIRM=1 DEMO_FLOWS_DIR=<live repo>/flows npx playwright test -c demo/playwright.config.mjs --headed demo/13-flow-test-call.spec.mjs
```

## Record

```sh
node scripts/demo_narrated_mux.mjs results/demo-out/13-flow-test-call results/demo-out/13-flow-test-call/admin.webm docs/demo/13-flow-test-call/13-flow-test-call-demo.mp4
```

Check the MP4 is at most 2 MB, then run `python3 scripts/check_demo_assets.py`. Scan frames for the chat text before you publish.

## Notes

- The simulator's "Watch this chat on the Live wall" link opens a new tab, which the recording does not capture. The spec uses the sidebar.
- The call id comes from the simulator's create response, so the spec opens the right row on the wall.
- Unverified until the first live take: the wall lists ended chats, and its row opens on click.
