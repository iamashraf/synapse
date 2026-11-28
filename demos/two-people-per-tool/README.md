# Two people per tool

One admin drafts a tool and cannot approve it, on the page or by calling the server. A second admin approves it. Every step and the refusal are in the tool's audit trail (ADR 0140).

> Status: recorded 2026-11-28, take 1 after rehearsals 1 to 4 (1:32, 1.4 MB): [two-people-per-tool-demo.mp4](two-people-per-tool-demo.mp4). Live only: the fixture console has one user.

## What it shows

| Chapter | Proof on screen | Function ids | Time |
|---|---|---|---|
| Open | Cards: the outcome, the title | - | 0:00 |
| The author | Card "Drafted through the console API"; Tools page intro; the new tool's row in Draft; Approve off with "Someone else must approve a tool you created."; card "Straight to the server"; Details, the audit trail row `tools.approve` `refused` `own_tool_move` | FE11 | 0:09 |
| The second admin | Same row, Approve on; the dialog "... will move from draft to approved ... Callers still cannot use it."; "... is now approved."; the Approved pill; the trail row `tools.approve` `success` with another actor id | FE11 | 0:52 |

The spec also checks through the API: the author sees `yours: true`, the author's direct `POST /api/tools/<name>/approve` gets 403 `separation_of_duties` and the tool stays Draft, admin two sees `yours: false`, the tool ends `approved`, and the successful approve's actor differs from the refused one, which is the creator.

## Seats

| Seat | Login | Video |
|---|---|---|
| Author | `demo-admin-1` | `author.webm` |
| Approver | `demo-admin-2` | `approver.webm` |

The mux plays the author part, then the approver part, with a cross-fade. A chapter card opens each.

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
| One tool `two_people_<stamp>`, title `Demo branch hours <stamp>`, no connector, state approved | For good: there is no delete route | None possible from the console. The unique name keeps takes apart. An approved tool is not callable |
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
| Rehearsal 1 | Passed. After the approve click the light stayed on the place the dialog left. The spec now releases it before the click and moves it to the row |
| Rehearsal 2 | Passed, but the author video lost its black sync marker (a recorder stall), so it could not be muxed |
| Rehearsal 3 | Passed. Each take adds a row, so the new row sits at the bottom edge. The spec now centres it before the row beats |
| Rehearsal 4 | Passed, clean |
| Take 1 | Accepted: 1:32, 1,403,699 bytes, gaps ok (smallest 1.11 s, no stretch over 3 s). Tool `two_people_mx0wtwok`, actors 6 (refused) and 7 (approved) |

Each rehearsal also left an approved tool: `two_people_mx0wid4e`, `mx0wl79g`, `mx0wod8e`, `mx0wr8qi`. They show as rows above the new one.

## What it does not show

- Drafting on the page: the Tools page has no draft form, so the tool is created through the console API before the take.
- The author's direct request itself: it runs off screen under a card. Its refusal shows in the trail.
- Start canary, the canary allow-list, Activate, the ground check and connector hosts (FE9, FE10, FE12).
