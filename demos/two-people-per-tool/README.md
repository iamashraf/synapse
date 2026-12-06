# Two people per tool

One admin drafts a tool and a second admin approves it. Every step is in the tool's audit trail.

> Out of date: the author check is removed. One admin may create and approve their own tool (docs/release-notes.md, "Console tools"), and `synapse/console/tools_api.py` no longer answers `separation_of_duties`. The chapters below and `e2e/demo/two-people-per-tool.spec.mjs` still expect the author's approve to be refused, so a take fails until the demo is rewritten or retired.

> Status: not recorded. The spec and narration are written; earlier takes were deleted and the demo is re-recorded with a new narrator voice and audio encoding. Times are filled in after the first accepted take.

## What it shows

| Chapter | Proof on screen | Function ids | Time |
|---|---|---|---|
| Open | Cards: the outcome, the title | - | tbd |
| The author | Card "Drafted through the console API"; Tools page intro; the new tool's row in Draft; Approve off with "Someone else must approve a tool you created."; card "Straight to the server"; Details, the audit trail row `tools.approve` `refused` `own_tool_move` | FE11 | tbd |
| The second admin | Same row, Approve on; the dialog "... will move from draft to approved ... Callers still cannot use it."; "... is now approved."; the Approved pill; the trail row `tools.approve` `success` with another actor id | FE11 | tbd |

The spec also checks through the API: the author sees `yours: true`, the author's direct `POST /api/tools/<name>/approve` gets 403 `separation_of_duties` and the tool stays Draft, admin two sees `yours: false`, the tool ends `approved`, and the successful approve's actor differs from the refused one, which is the creator.

## Seats

| Seat | Login | Video |
|---|---|---|
| Author | `demo-admin-1` | `author.webm` |
| Approver | `demo-admin-2` | `approver.webm` |

The mux plays the author part, then the approver part, with a cross-fade. Each part opens on its seat's own screen, with no title card.

## Prerequisites

- The live demo stack, console on http://127.0.0.1:8900/.
- Roster users `demo-admin-1` and `demo-admin-2`, both admin only.
- The console's audit files readable by the per-tool trail (`/api/tools/<name>/audit`). If the tool-call chain fails its check, the trail answers 503 and the take fails.
- Narration clips made first (`scripts/demo_narration.sh two-people-per-tool`).

## Owner steps

1. Accept that each take leaves one approved tool in the Tools list (no delete route).
2. Run the take (below), then mux with two seats.

## State changed and clean up

| Change | Lasts | Clean up |
|---|---|---|
| One tool `two_people_<stamp>` (stamp: lower-case letters only), title `Demo branch hours <stamp>`, no connector, state approved | For good: there is no delete route | None possible from the console. The unique name keeps takes apart. An approved tool is not callable |
| Audit rows: `tools.create`, `tools.approve` refused `own_tool_move`, `tools.approve` success | For good | None |

`writes.json` in the case folder lists each write.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
scripts/demo_narration.sh two-people-per-tool
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md \
  perl -e 'alarm 400; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/two-people-per-tool.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $DEMO_OUT/two-people-per-tool
D=$DEMO_OUT/two-people-per-tool
node scripts/demo_narrated_mux.mjs $D demos/two-people-per-tool/two-people-per-tool-demo.mp4 --seat author=$D/author.webm --seat approver=$D/approver.webm
python3 scripts/check_demo_assets.py
```

Paste the printed `chapters.txt` times into the table above. By hand: [GUIDE.md](GUIDE.md).

## Takes

| Run | Result |
|---|---|
| None | Not recorded yet. |

## What it does not show

- Drafting on the page: the Tools page has no draft form, so the tool is created through the console API before the take.
- The author's direct request itself: it runs off screen under a card. Its refusal shows in the trail.
- Start canary, the canary allow-list, Activate, the ground check and connector hosts (FE9, FE10, FE12).
