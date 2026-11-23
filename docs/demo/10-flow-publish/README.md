# Demo 10: publish a draft and read the gate

Shows the Publish button on a Draft version of `demo_studio_flow`. The dialog says what changes. On confirm the gate runs three checks (validation, prompts_active, walk) and the result dialog lists them.

## What it shows

1. A Draft version in the editor and the Publish button.
2. The dialog: which version becomes published, the current one retired, phone numbers keep their versions.
3. The result: three gate checks, each Passed (walk shows "N of M edges covered").
4. The version now shows as Published.

## Needs

- Console role `demo-admin-1`.
- Narration clips from `scripts/demo_narration.sh` (tts network).
- `DEMO_FLOWS_DIR` pointing at the live stack's `flows/` folder (for the backup).
- Active prompts for the agents in the flow (`general_help`, `lost_card`). Otherwise the gate refuses and the spec fails.

## Leaves behind

- `demo_studio_flow` has a published version. A version cannot be un-published. The next publish retires it. Nothing is bound to a phone number.
- When the newest version is not a Draft, the spec first adds the same content again as a new Draft (flows cannot be deleted). It seeds the starter when the flow does not exist.
- Before any write the spec copies `flows/` to `results/demo-out/10-flow-publish/flows-backup/` and logs each write to `writes.json`.
- Publishing makes call-state reload its flows. No model calls.

## Run

```sh
scripts/demo_narration.sh 10-flow-publish
cd e2e && DEMO_CONFIRM=1 DEMO_FLOWS_DIR=<live repo>/flows npx playwright test -c demo/playwright.config.mjs --headed demo/10-flow-publish.spec.mjs
```

Each of the demos 05 to 07 starts from the starter graph, so only the last edit is in the newest Draft. Run this one before demo 13, which needs a published `demo_studio_flow`.

## Record

```sh
node scripts/demo_narrated_mux.mjs results/demo-out/10-flow-publish results/demo-out/10-flow-publish/admin.webm docs/demo/10-flow-publish/10-flow-publish-demo.mp4
```

Check the MP4 is at most 2 MB, then run `python3 scripts/check_demo_assets.py`.
