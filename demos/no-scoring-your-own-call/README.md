# No scoring your own call

> Status: not recorded. The spec and `narration.json` are written; nothing has run against the live stack, and no clips are made.

A supervisor cannot score a call they handled: the score panel is read only and says why. About 45 seconds, 9 lines, one seat. Plan id SP02, authored against the current product (the review page's `can_score_reason` is `own_call` when the signed-in person is among the call's handlers; ADR 0081).

## Seats

| Seat | Login | On camera |
|---|---|---|
| supervisor | `demo-sup-1` | Quality, then one review page |

## Chapters

| Chapter | Proof on screen | Function ids |
|---|---|---|
| Open | Title card | |
| 1 Quality, the own call | Nav "Quality", filter "All", the row of a call the supervisor took over, the "Score" panel with the pill "Read only", "You handled this call, so someone else must score it", no radios, no "Save score" | SV11 |

The spec asserts the pill, the sentence, zero radios and zero Save buttons. Ids on screen are cut to dots plus 4 characters.

## What it does not show

- The server refusal of a score on an own call (`PUT /api/reviews/<id>/score` answers 403 `own_call` and audits `own_call_score`). The page never sends it: its panel is already read only. The narration says the server "applies the same rule" from the code, not from the screen.
- A call someone else can score (supervisor-shift shows that).

## Owner steps before each take

1. One ended call that `demo-sup-1` handled exists. A take-over counts: transfer-and-coach leaves one, and the demo changes nothing about it. Or set `DEMO_CALL_ID` to such a call. The spec looks through the newest 25 reviews for `can_score_reason: own_call` and refuses with none.
2. Clips made: `scripts/demo_narration.sh no-scoring-your-own-call`.

## What a take changes

Nothing is written. Opening a review is recorded in the audit log (the page says so).

## Takes

| Run | Result |
|---|---|
| not recorded yet | |

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/no-scoring-your-own-call
scripts/demo_narration.sh no-scoring-your-own-call
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md \
  perl -e 'alarm 300; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/no-scoring-your-own-call.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/supervisor.webm demos/no-scoring-your-own-call/no-scoring-your-own-call-demo.mp4
python3 scripts/check_demo_assets.py
```

Dry run offline: `cd synapse/console/web && npm run dev:shots`, then `DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174` with the same spec (the fixture console's first row is used).

## Before recording: UNVERIFIED

- The whole spec, live and on the fixture console (no `node_modules` in the authoring worktree).
- That the All list shows the own call at the index computed from `/api/reviews?state=all` (same ordering rule as supervisor-shift).
- That the Score panel is found by its heading "Score" (`.panel` filter).
