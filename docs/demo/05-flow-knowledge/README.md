# Demo 05: edit an AI step and save a draft

Shows the flow editor on `demo_studio_flow`. The AI step that answers from the knowledge base gets an entry line and a lower turn limit. The tool list is shown read only. The edit is saved as a new Draft version.

## What it shows

1. The editor on the newest version, with the canvas.
2. Select the `help` step (the AI step, agent `general_help`, tool `search_knowledge`).
3. Entry line: choose Greeting, and the fixed text appears.
4. Turn limit: type 50. The allowed range (1 to 500) is shown.
5. The tool list is read only.
6. "No errors", Save draft, "Draft saved.", the version is a Draft.

## Plan difference

The plan said "add steps, connect events". The editor cannot save an added step yet: it names the step `say-1`, and the server accepts only step ids that match `[a-z][a-z0-9_]{0,23}`. The demo therefore edits a step that exists. The starter flow already has its steps, tools and connections (seeded by API).

## Needs

- Console role `demo-admin-1`.
- Narration clips from `scripts/demo_narration.sh` (tts network).
- `DEMO_FLOWS_DIR` pointing at the live stack's `flows/` folder (for the backup).

## Leaves behind

One new Draft version of `demo_studio_flow`. Flow versions cannot be deleted. When the newest version is not the starter shape, the spec first adds one more Draft with the starter graph, so each take edits the same thing. Before any write the spec copies `flows/` to `results/demo-out/05-flow-knowledge/flows-backup/` and logs each write to `writes.json`. It spends no model calls.

## Run

```sh
scripts/demo_narration.sh 05-flow-knowledge
cd e2e && DEMO_CONFIRM=1 DEMO_FLOWS_DIR=<live repo>/flows npx playwright test -c demo/playwright.config.mjs --headed demo/05-flow-knowledge.spec.mjs
```

## Record

```sh
node scripts/demo_narrated_mux.mjs results/demo-out/05-flow-knowledge results/demo-out/05-flow-knowledge/admin.webm docs/demo/05-flow-knowledge/05-flow-knowledge-demo.mp4
```

Check the MP4 is at most 2 MB, then run `python3 scripts/check_demo_assets.py`.

## Unverified until the first live take

- Whether the starter graph is accepted by the live prompt registry. The spec validates it before the first write. It was proved valid offline with the worktree's prompts.
