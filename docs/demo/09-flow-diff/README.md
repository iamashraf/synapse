# Demo 09: compare two versions

Shows the Compare with list on a flow's page. It lists what changed from an older version to the open one: steps added, removed or changed, connections added or removed. Read only.

## What it shows

1. Open the newest version of a live flow.
2. Choose an older version in Compare with.
3. Read the lists: added, removed and changed steps, added and removed connections.
4. Clear the comparison (No comparison).

The spec picks the flow with the most versions and, as the older version, the newest one whose steps or connections differ from the newest. If none differ, it takes the previous version and the page says "No differences".

## Needs

- Console role `demo-admin-1`.
- A live flow with at least two versions.
- Narration clips from `scripts/demo_narration.sh` (tts network).

## Leaves behind

Nothing. No write, no model call.

## Run

```sh
scripts/demo_narration.sh 09-flow-diff
cd e2e && DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/09-flow-diff.spec.mjs
```

Set `DEMO_ROSTER` when the worktree has no `secrets/` folder.

## Record

```sh
node scripts/demo_narrated_mux.mjs results/demo-out/09-flow-diff results/demo-out/09-flow-diff/admin.webm docs/demo/09-flow-diff/09-flow-diff-demo.mp4
```

Check the MP4 is at most 2 MB, then run `python3 scripts/check_demo_assets.py`.

## Notes

- The narration describes the lists in general. If the chosen pair has no changed step, the line "A changed step lists each field..." is still true but shows nothing. Pick another flow in that case.
