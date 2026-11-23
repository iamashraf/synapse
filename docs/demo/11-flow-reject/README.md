# Demo 11: reject a draft with a reason

Shows the Reject button on a Draft version of `demo_studio_flow`. A reason is required. The version becomes Rejected and can no longer be published or bound to a phone number.

## What it shows

1. A Draft in the editor, with Publish and Reject.
2. The Reject dialog and what it does.
3. Confirming with no reason: "Say why."
4. Confirming with a reason. The state is Rejected and both buttons are gone.

The reason is a fixed demo sentence: "Demo: this draft is not needed."

## Needs

- Console role `demo-admin-1`.
- Narration clips from `scripts/demo_narration.sh` (tts network).
- `DEMO_FLOWS_DIR` pointing at the live stack's `flows/` folder (for the backup).

## Leaves behind

- One Rejected version of `demo_studio_flow`. Versions cannot be deleted.
- When the newest version is not a Draft, the spec first adds the same content again as a new Draft. It seeds the starter when the flow does not exist.
- Before any write the spec copies `flows/` to `results/demo-out/11-flow-reject/flows-backup/` and logs each write to `writes.json`. No model calls.

## Run

```sh
scripts/demo_narration.sh 11-flow-reject
cd e2e && DEMO_CONFIRM=1 DEMO_FLOWS_DIR=<live repo>/flows npx playwright test -c demo/playwright.config.mjs --headed demo/11-flow-reject.spec.mjs
```

## Record

```sh
node scripts/demo_narrated_mux.mjs results/demo-out/11-flow-reject results/demo-out/11-flow-reject/admin.webm docs/demo/11-flow-reject/11-flow-reject-demo.mp4
```

Check the MP4 is at most 2 MB, then run `python3 scripts/check_demo_assets.py`.
