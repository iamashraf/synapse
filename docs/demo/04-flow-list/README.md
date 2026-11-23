# Demo 04: the call flows list

Shows the Call flows page: one row per flow, one flow's version history, the state of each version and its SHA-256 fingerprint. A narrator explains each part. Read only.

## What it shows

1. The list: published version, version count, latest state. (The Phone numbers column reads None for every flow: the flows API returns no bindings, so the demo does not use it.)
2. One flow's history, newest first, with the state of each version.
3. Copying a fingerprint (the toast reads "Copied.").
4. Opening a version.

The spec picks the live flow with the most versions at run time and names no fixed flow.

## Needs

- Console role `demo-admin-1` (roster user, see `DEMO_ROSTER`).
- At least one live flow with two or more versions.
- Narration clips from `scripts/demo_narration.sh` (they need the tts network).

## Leaves behind

Nothing. The spec writes no flow, line or audit row, and spends no model calls.

## Run

```sh
scripts/demo_narration.sh 04-flow-list
cd e2e && DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/04-flow-list.spec.mjs
```

Set `DEMO_ROSTER` when the worktree has no `secrets/` folder.

## Record

The take writes `results/demo-out/04-flow-list/admin.webm` and `cues.json`. Mix and mux:

```sh
node scripts/demo_narrated_mux.mjs results/demo-out/04-flow-list results/demo-out/04-flow-list/admin.webm docs/demo/04-flow-list/04-flow-list-demo.mp4
```

Check that the MP4 is at most 2 MB, then run `python3 scripts/check_demo_assets.py`.

## Unverified until the first live take

- The copy toast needs the clipboard permission the spec grants. If it reads "Could not copy.", the spec fails on purpose.
