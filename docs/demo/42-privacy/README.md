# 42 Privacy: erase one customer

A superuser reads the consent counts, erases one demo customer with the double check, then finds the row on the Audit log page. About 1 minute of narration. Spec: `e2e/demo/42-privacy.spec.mjs`.

## What it needs

- The live console, the roster and the `superuser` account.
- Owner approval. This **cannot be undone** for the customer.
- Two switches: `DEMO_CONFIRM=1` and `DEMO_ERASE_CONFIRM=1`.
- A demo customer in `DEMO_ERASE_CUSTOMER` (default `C2003`). The spec refuses any id other than C2001 to C2003.

## What it leaves behind

- That customer's memory, voiceprint and consent are gone. Reseed after the take: `DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh` (see [reseed-demo-callers.md](../reseed-demo-callers.md)). The reseed resets customers, cards and card orders only. It does not restore the voiceprint or consent: re-enrol the persona if a voice demo needs it, or erase only a persona no voice demo uses.
- Two audit rows (attempt and result) with the masked id `C**03`.
- `writes.json` holds the erase and the consent counts before and after. No file in `flows/` changes.

## Product notes

- The counts are totals for all customers. They may not change if the persona was never enrolled. The video does not claim they change.
- A partial erase shows "Only partly erased." and fails the take. Run the take again after the reseed.
- The console allows 3 erases a minute per session.

## Record it

```sh
scripts/demo_narration.sh 42-privacy                      # voice clips, needs the TTS container
cd e2e && DEMO_CONFIRM=1 DEMO_ERASE_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/42-privacy.spec.mjs
cd .. && node scripts/demo_narrated_mux.mjs results/demo-out/42-privacy results/demo-out/42-privacy/superuser.webm docs/demo/42-privacy/42-privacy-demo.mp4
```

Output goes to `$DEMO_OUT/42-privacy/` (default `results/demo-out`): `cues.json`, `writes.json`, the `.webm` files. Do not commit them. Commit only the MP4 (at most 2 MB). Check the MP4 by eye before you upload it.
Offline dry run: see [the narration kit](../narration-kit.md#dry-run-offline-fixture-console). It only proves the page renders in fixture mode.
