# 43 Overview: the cards and the recent audit

The Overview page shows one card per area, then the Recent audit card, then opens the full Audit log. About 1 minute of narration. Read only. Spec: `e2e/demo/43-overview.spec.mjs`.

## What it needs

- The live console, the roster and the account `demo-admin-sup` (admin and supervisor).
- A plain admin (`demo-admin-1`) cannot record this demo as planned. Its Overview has only the Flows, Phone numbers and Specialist agents cards. The cost, Quality and audit cards need the supervisor role.

## What it leaves behind

Nothing. The spec only reads. No `writes.json` is made.

## Product notes

- The figures come from the live stack on the day. Figures are shown, not narrated, so the narration stays true when they change.
- The audit rows show staff names and actions, no secrets. Look at them before you publish.

## Record it

```sh
scripts/demo_narration.sh 43-overview                      # voice clips, needs the TTS container
cd e2e && DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/43-overview.spec.mjs
cd .. && node scripts/demo_narrated_mux.mjs results/demo-out/43-overview results/demo-out/43-overview/admin.webm docs/demo/43-overview/43-overview-demo.mp4
```

Output goes to `$DEMO_OUT/43-overview/` (default `results/demo-out`): `cues.json`, `writes.json`, the `.webm` files. Do not commit them. Commit only the MP4 (at most 2 MB). Check the MP4 by eye before you upload it.
Offline dry run: see [the narration kit](../narration-kit.md#dry-run-offline-fixture-console). It only proves the page renders in fixture mode.
