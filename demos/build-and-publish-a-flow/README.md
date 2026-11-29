# Build and publish a flow

An admin adds a step to a small call flow. The live check refuses to save while the step is unreached. They connect it, save a draft, read its SHA-256, publish it through the gate checks, and test it in a real chat whose path shows on the call page.

> Status: not recorded. The spec and narration are written; earlier takes were deleted and the demo is re-recorded with a new narrator voice and audio encoding. Times are filled in after the first accepted take.

## What it shows

| Chapter | Proof on screen | Function ids | Time |
|---|---|---|---|
| Edit the flow | Call flows list, newest version of `publish_demo_line` opened, Add step, "Hand to a person", Tidy, Queue `general` | FE1, FE2 | tbd |
| The live check blocks a gap | The step's Issues list, Save draft off with "Fix 1 error before saving.", help's timeout re-pointed to `escalate_1`, "No problems", "Draft saved.", the Draft pill | FE2 | tbd |
| Publish with SHA-256 | The bar's SHA tooltip "SHA-256 ...", the publish dialog ("1 step added (escalate_1).", "No caller gets vN yet."), gate checks Passed, Published with the same SHA | FE1, FE4 | tbd |
| Test it in a chat | Lines: Branch hours and fees switched to the new version; Caller simulator: real-call warning, a question, the reply, End chat | FE5, FE6 | tbd |
| Its path | End chat, then the chat's call page (opened by its id): the Flow fact `publish_demo_line@vN`, "Path taken" with `help` | AG3 (B2), SV2 | tbd |

The spec checks each claim through the console API too: the saved draft has `escalate_1` reached by help's timeout, the published version is the edited one with the SHA shown, the line ran the demo flow, the chat ran that version.

## Seats

One seat, `demo-admin-sup` (admin and supervisor). Admin covers Flows, Lines and the simulator. Supervisor covers the call page.

## Prerequisites

- The live demo stack, with the console on http://127.0.0.1:8900/.
- `DEMO_FLOWS_DIR` set to the absolute path of the live stack's `flows/` (the main checkout). The spec backs it up to `$DEMO_OUT/build-and-publish-a-flow/flows-backup` before its first write.
- The `general` line ("Branch hours and fees") public and not on `publish_demo_line`. `DEMO_LINE` picks another public line.
- Nobody else using that number, or running another flow demo, for the two minutes it points at the demo flow.
- Narration clips made first (`scripts/demo_narration.sh build-and-publish-a-flow`).

## Owner steps

1. Pick a slot when no other agent's take binds `general`.
2. Run the take (below). It spends one model reply: book it in the demo spend ledger.
3. Check `writes.json` and that `general` is back on its usual flow.

## State changed and clean up

| Change | Lasts | Clean up |
|---|---|---|
| Flow `publish_demo_line` and its versions | For good: the API has no delete | Each take reuses it. Removing it is an owner step (delete `flows/publish_demo_line/` and its `registry.json` entry with the console stopped) |
| Off camera, before the marker: the starter as the newest version; from the second take on, the starter published so the dialog diffs against it | For good | None. Every take seeds the same starter |
| The edited version, published | For good | Bound to no number. The next take publishes the starter on top |
| `general` bound to the demo flow | About two minutes | Put back by API under the end card, and again in `finally` with a check |
| One test chat | A call record, one `sim.create` audit row, one model reply | Book the reply |

If the browser dies before `finally`, `general` can stay on the demo flow. The next take then refuses and says so. Bind it back on the Lines page.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
scripts/demo_narration.sh build-and-publish-a-flow
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md DEMO_FLOWS_DIR=/abs/path/to/live/flows \
  perl -e 'alarm 600; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/build-and-publish-a-flow.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $DEMO_OUT/build-and-publish-a-flow
node scripts/demo_narrated_mux.mjs $DEMO_OUT/build-and-publish-a-flow $DEMO_OUT/build-and-publish-a-flow/admin.webm demos/build-and-publish-a-flow/build-and-publish-a-flow-demo.mp4
python3 scripts/check_demo_assets.py
```

There is no fixture dry run: the fixture console has no chat backend and no `publish_demo_line`. By hand: [GUIDE.md](GUIDE.md).

## Takes

| Run | Result |
|---|---|
| None | Not recorded yet. |

## What it does not show

- Compare versions, roll back and reject (FE3, FE4 reject). j7 showed them.
- Undo, the Problems list jump, Builder chat drafts.
- Putting the number back: it happens by API under the end card.
- The chat's row on the Live wall: the wall lists live calls only, so the take opens the call page by its id.
- A test-only line: none exists, so a public number is bound for the take.
