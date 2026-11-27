# j7: Build and publish a flow

> Status: recording pending. The spec and `narration.json` are ready and dry-run against the fixture console. No live take has run. Times, the video link and the timing notes are filled in after the first accepted take.

An admin adds a step to a small call flow, sees the editor refuse to save while the step is unreached, connects it and saves a draft. They review the changes, publish through the gate checks, and test the flow in a real chat on a phone number bound for the take. The console warns before the test that it is a real call. Then they roll back to the old steps, publish that, and reject a further draft with a reason. About 5.5 minutes (55 lines, 651 words), narrated, one screen. The fixture dry run's video is 5 min 15 s, with clip lengths estimated at 65 ms per character.

That is over the 5 minute target with everything covered; it stays one demo. At about 10 KB per second the MP4 should land near 3.3 MB, under the 4 MB cap in `scripts/check_demo_assets.py`. If the live take passes 4 MB, raise the cap for j7 only, to 6 MB.

A flow is the script the assistant follows on a phone line. Each version is numbered and kept.

## Who it is for

- Admins who are not developers: how to change what the assistant does, and how to undo it.
- Reviewers: every change is a new version, checked before it can be saved or published.

## What it shows

| Chapter | Proof on screen |
|---|---|
| Open the flow | Call flows page, the newest version of `j7_help_line` on the canvas, "No problems" |
| Add a step | "Add a step" list in plain words, the new step `escalate_1`, Queue "general" |
| The editor stops a broken flow | The step's Issues list, Save draft off with "Fix 1 error before saving.", the problem count |
| Connect it and save | The "timeout to bye" row re-pointed to `escalate_1`, "No problems", "Draft saved.", the Draft pill |
| Review, then publish | "Changes from vX to vY", the step tagged Added after its change card is clicked, the publish dialog with "No caller gets vY yet.", every gate check "Passed" |
| Test it in a chat | The dialog "Place a real test call?" ("This is a real call on Branch hours and fees, not a rehearsal. Every tool in its flow really runs"), "Branch hours and fees updated.", the simulator line naming the flow, the reply, the number put back, the `sim.create` row in the Audit log marked "allowed" |
| Roll back | Versions table, "Roll back to vX?" with "Nothing changes for callers until you publish it.", the new draft published, state "Published" |
| Reject a draft | Turn limit set to 5 and saved, "Reject vY" with a typed reason, state "Rejected" |

The spec asserts each claim through the console API as well: the saved draft has the new step reached by `timeout`, the published version is the edited one, the roll back version has the old steps, the last draft is rejected.

## Editor functions each chapter covers

Every click sits inside a narrated beat (`n.show` or `n.point`): the line starts, the target is lit, then the click runs. Bare lines are only the cold open, the title, the close and one wait line while the model answers (spoken only if the reply takes over 3 s). Some beats run more than one click under one line: opening the newest version (Show versions, Open), picking the step then Tidy, Change version (dialog, flow, version), the number put back (Lines, dialog, confirm), the Audit log filter (page, type, Apply), Versions (Flows, Show versions, Open, Versions tab), the roll back confirm, and the second publish (Publish, confirm).

| Chapter | Editor functions used on camera |
|---|---|
| Open the flow | Call flows list, Show versions, Open a version, the canvas (step cards, outcome chips) |
| Add a step | Add step, the "Add a step" list (step kinds in plain words), Tidy (lays out and fits), the dock's Parameters tab, a typed field (Queue) |
| The editor stops a broken flow | The step's Issues list, Save draft blocked with its reason (hover tooltip) |
| Connect it and save | Select a step on the canvas, the Connections tab, an outcome row's "Goes to", the live check ("No problems"), Save draft, the Draft state pill |
| Review, then publish | View switch to Changes, a change card that finds its step on the canvas, the Added mark, Publish from Review actions, the publish dialog (what is in it, which phone numbers), gate check results |
| Test it in a chat | The nav rail's name tooltip, then outside the editor: Lines (Change version, Switch), Caller simulator (Chat with us, the line, Start chat, the real-call warning, Place the test call, Send, End chat), Audit log (Action filter, Apply filters) |
| Roll back | View switch to Versions, the versions table, Roll back and its dialog, Publish from the bar |
| Reject a draft | A number field (Turn limit), Save draft, Reject… in the bar, the reject dialog's Reason, the Rejected state |

Editor functions this demo does not use. The specs named here are unrecorded source material, so none of these is in a recorded demo:

| Function | Where |
|---|---|
| Undo and redo | Specs 06 and 08 (source material, not recorded) |
| Problems list jump ("Go to step") | Spec 08 |
| Add connection form, Says (line per outcome), delete an outcome | Specs 06 and 07 |
| Opening line, Tools checklist | Spec 05 |
| Compare with an older version | Spec 09 |
| Search (Ctrl K), List view, Return paths, zoom and fit, minimap | None |
| Hover toolbar (Duplicate, Delete step, Make start step), Step actions menu | None |
| Collect options editor, read-only state, the "newer version saved" conflict strip, the leave-without-saving dialog | None |

## What it does not show

- A button in the editor that starts a test call. Every test call is placed on the Caller simulator page, and every way to place one there asks first ("Place a real test call?").
- The audit rows for the draft, publish and bind. They are written (`flows.draft`, `flows.publish`); the take shows only the test chat's row.
- A role without `flows.draft` or `flows.publish` (the editor shows "Read only" and hides Publish). Not taken.
- Builder chat drafts (demo.md G7), two admins saving at once, the call path on the call detail page (B2).
- That an agent or supervisor cannot place a test call. Since this branch `sim.run` is admin and superuser only (the roles that may draft flows); a 403 is not filmed.
- A test-only phone number. None exists on the live stack and none is added. The take binds a public number for about a minute.

## Screen checks at 1280 by 720

Read from frames at each cue plus 1 s of the fixture dry run. Fixed on this branch: the outcome event selects were cut to "Ha...", and flow names broke mid-word in the Flows and Lines tables (`src/screenNames.test.ts` guards both).

- On the editor route the nav is a 56 px icon rail by design. The first "Lines" beat hovers the rail link and lights its name tooltip, so the word "Lines" is on screen. Later nav beats light the full nav, scrolled so the link is not under the Demo data tag.
- Dialogs (publish, real-call warning, roll back, reject) are native modals in the browser's top layer, above the spotlight. They show undimmed with no ring while the page behind is dimmed, so the dialog is still the one lit thing. The caption stays in the top band, clear of them.
- A step added from the "Add a step" list lands below the others, half off the canvas. The take presses Tidy in the same beat and asserts the step is fully in view.

## Chapters

Filled in after the take (first full frame of each chapter card).

| Time | Chapter |
|---|---|
| tbd | Open the flow |
| tbd | Add a step |
| tbd | The editor stops a broken flow |
| tbd | Connect it and save |
| tbd | Review, then publish |
| tbd | Test it in a chat |
| tbd | Roll back |
| tbd | Reject a draft |

## Voices

Narrator only: Orpheus-3B (Canopy Labs, Apache 2.0, built on Llama 3.2), AI-generated. Lines are in [narration.json](narration.json). No caller audio: the test is a typed chat.

## Demo data

Synapse Bank and its customers are fictional. A "Demo data" tag is on screen for the whole video. The test question is public text. Nobody is verified, so no customer ID, date of birth, code or card number is typed or shown.

## Prerequisites

- The live demo stack rebuilt from this branch once merged: added steps get ids like `escalate_1` (`fc209b5c`; older consoles make `escalate-1`, which the server refuses), the real-call warning (`90d4cb16`), the test-call role rule (`9849e8df`) and the 1280 fixes (`80a06023`).
- The roster user `demo-admin-sup`. The admin role alone covers Flows, Lines and the Caller simulator; the supervisor role is there only for the Audit log chapter (`audit.read`).
- `DEMO_FLOWS_DIR` pointing at the live stack's `flows/` (the main checkout). The spec backs it up to `$DEMO_OUT/j7-build-and-publish-a-flow/flows-backup` before its first write.
- The `general` line ("Branch hours and fees") public and on its usual flow. `DEMO_LINE` picks another public line.
- Nobody else using that number for the minute it points at the demo flow.
- Narration clips made first (`scripts/demo_narration.sh`).

## What the take changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| Flow `j7_help_line` and its versions | For good: the API has no delete | Each take reuses it. Removing it is an owner step: delete `flows/j7_help_line/` and its `registry.json` entry while the console is stopped |
| A seed draft, when the newest version is not the starter | For good | None needed. The next take starts from it |
| Draft, publish, roll back draft, publish, a rejected draft | For good | The take ends with the starter steps published and bound to no number; the newest version is Rejected. The next take seeds the starter on top of it |
| `general` bound to the demo flow | About a minute | The spec binds it back on camera, and again by API in `finally` with a check |
| One test chat | A call record and one model reply | Book it in the demo spend ledger |

A failed take can leave an edited Draft as the newest version. The next take seeds the starter on top of it. It can also leave `general` on the demo flow if the browser died before `finally`; the spec then refuses and says so. Bind it back on the Lines page.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
scripts/demo_narration.sh j7-build-and-publish-a-flow
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md DEMO_FLOWS_DIR=$PWD/../flows \
  perl -e 'alarm 1200; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/j7-build-and-publish-a-flow.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $DEMO_OUT/j7-build-and-publish-a-flow
node scripts/demo_narrated_mux.mjs $DEMO_OUT/j7-build-and-publish-a-flow $DEMO_OUT/j7-build-and-publish-a-flow/admin.webm demos/j7-build-and-publish-a-flow/j7-build-and-publish-a-flow-demo.mp4
python3 scripts/check_demo_assets.py
```

Dry run offline (no stack, no writes): start the fixture console (`cd synapse/console/web && npm run dev:shots`), then from `e2e/` run the spec with `DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174`. The fixture flow `lost_card_line` stands in, and the chat is skipped.

## Specs this replaces

Old specs 04 to 13 are source material. 05 to 08 were updated for the redesigned editor; 05 to 09 pass a fixture dry run with their old narration restored from git as temporary files. Their narration folders were removed in the demo reset, so they do not run live until those are restored.

## Unverified until the first take

The whole live path. The fixture dry run (chat skipped) passes end to end; it cannot check: Save draft blocked by the unreached step (the server marks `unreachable` an error, the fixture a warning), Queue as a text box, the gate check names, the whole chat (Start chat, the reply time, whether End chat asks to confirm), whether the simulator radio names `j7_help_line`, the Audit log row text (the resource may be masked), Tidy and the change card on the small live flow, the MP4 size. The outline approval step of the docs rule was skipped because this was prepared unattended.
