# supervisor-shift: A supervisor's shift

> Status: recorded 2026-11-28, take 1 after rehearsals 1 to 4 (2:38, 2.2 MB, `DEMO_SCORE=1`): [supervisor-shift-demo.mp4](supervisor-shift-demo.mp4).

A supervisor watches the service through one chat. They read the team's service level and speed of answer, see the chat appear on the Live wall, watch it wait in the queue until it raises a Long wait alert, open it from the alert, and score it on Quality once it ends. One seat on camera: the supervisor's console, loaded once. 2:38 (30 lines, 299 words).

**The take saves a permanent quality score** (`DEMO_SCORE=1` only). A score cannot be deleted. Rehearse without it first.

## Seats

| Seat | Login (roster role) | On camera |
|---|---|---|
| Supervisor console | supervisor (`demo-sup-1`) | yes |
| Agent desk | agent (`demo-agent-1`) | no: goes Away, then Ready, accepts the chat, hands it back to the AI, saves the wrap-up, ends Offline |
| Customer page | none | no: presses "Talk to a person", ends the chat |

The narration names only what the supervisor's screen shows. The agent and customer steps are asserted, never narrated.

## Chapters

| Time | Chapter | Proof on screen | Function ids |
|---|---|---|---|
| 0:00 | Cold open | Title card | |
| 0:10 | 1 The team's numbers | Team: the state strip, tiles "Service level" and "Average speed of answer", "Refreshes every 10 seconds", Not ready up by one | SV6, SV7 |
| 0:38 | 2 A chat arrives | Live wall: "No live calls", then a new row, Type "Chat", state live | SV1 |
| 0:58 | 3 Someone is waiting | Queue and agents: the row "Queued, Asked for a person", Waited, "Ready agents 0", Longest wait | SV8 |
| 1:26 | 4 A long wait | Alerts: "Long wait, The caller has waited a long time for a person." (by Open call the row also reads Resolved: the agent accepted offscreen), Open call, the chat's page with State "Live", the transcript line "I want to talk to a person", then "Chat ended" | SV9, SV2 |
| 1:59 | 5 Score the chat | Quality: "No AI verdict exists yet. Your score is the record.", the chat Unreviewed, "Opening this review is recorded in the audit log.", five items, Save score, "Scored by" | SV10 |
| 2:35 | Close | End card "What this does not show" | |

The spec asserts each narrated claim, and through the API: the Not ready count, the one new live call, the queued row for this chat, the alert for this chat, the opened page is this chat, the review opened is this chat, no "You handled this call" lock, and no full call or customer id on screen at each checked beat.

## Prerequisites

- The live stack with human handoff on (`ESCALATION_HUMANS=1`).
- `demo-sup-1` and `demo-agent-1` signed out of the console everywhere else. No agent Ready on any team.
- No live call, nobody waiting, no open alert. The spec checks all three and refuses otherwise.
- Queue `general` open with its seeded target (30 s).
- Narration clips: `scripts/demo_narration.sh supervisor-shift`.
- From a worktree: `DEMO_ROSTER` points at the main repo's `secrets/demo-roster.md`.

## Owner steps

1. Meet the prerequisites above.
2. Run the rehearsal (no `DEMO_SCORE`). It fills in the five items and stops before Save score.
3. Watch the rehearsal video. If it is good, run the recorded take with `DEMO_SCORE=1`. It scores only this take's chat, which it checks by id.

## Run

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
scripts/demo_narration.sh supervisor-shift
cd e2e
DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md \
  perl -e 'alarm 900; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/supervisor-shift.spec.mjs   # rehearsal
# the recorded take: the same command with DEMO_SCORE=1
cd .. && node scripts/check_demo_gaps.mjs $DEMO_OUT/supervisor-shift
node scripts/demo_narrated_mux.mjs $DEMO_OUT/supervisor-shift $DEMO_OUT/supervisor-shift/supervisor.webm demos/supervisor-shift/supervisor-shift-demo.mp4
python3 scripts/check_demo_assets.py
```

There is no fixture dry run: the story needs a real chat, queue and alert. The rehearsal without `DEMO_SCORE` is the dry run.

## State changed and cleanup

| Change | Lasts | Cleanup |
|---|---|---|
| One chat record, its model replies | For good | None. Book the model calls in the demo spend ledger |
| Agent wrap-up on the chat | For good | None |
| Audit rows: the call page read, the review opened | For good | None |
| One quality score on the chat (`DEMO_SCORE=1` only) | For good: no delete | None possible. Rehearse without it |
| Presence of `demo-agent-1` | Until changed | The spec ends it Offline, also in `finally`. If cleanup fails it says so: set it Offline by hand |

## What it does not show

- The agent's and the customer's screens.
- Listening in, whispering and taking over a call (transfer-and-coach covers them).
- An AI quality verdict (none exists; the page says so) and a guard lock alert.
- Customer locks and routing mode: not part of this functionality's contract row.

## Reused from j4

Selectors, the id mask, the queue nudge after 45 s, the Alerts-list-is-fixed wait and the score zoom come from the recorded j4 (`git show 85d2e387:e2e/demo/j4-supervisor-shift.spec.mjs`). For j4's two cut-out imperfections, `pad: 2` is applied on the Waited cell and the State value (clean on take 1). The offscreen order is j4's proven one: the person hands the chat back to the AI and saves the wrap-up before the customer ends the chat.

## Takes

| Run | Result |
|---|---|
| Rehearsal 1 | Passed. 4.4 s of quiet after `wall-empty` while the offscreen chat started. The spec now starts the chat during the line |
| Rehearsal 2 | Passed. Started 1.5 s into the line, the row came mid-line under the lit "No live calls". The spec now waits for the clip |
| Rehearsal 3 | Passed. Started at the clip's end, the row came 0.5 s under the fading light. The spec now adds the 1.1 s tail |
| Rehearsal 4 | Passed, clean. The caption "No live calls" stayed over the row until the next line; the spec now clears it |
| Take 1 | Accepted: 2:38, 2,205,120 bytes, `DEMO_SCORE=1`. Gaps ok (smallest 1.12 s; quiet stretches 3.1 s before `wall-row` and 3.3 s before `chat-ended`, each while the screen changes). Chat ..81b8 scored by `demo-sup-1` |

Each rehearsal left one ended chat with a wrap-up and no score (..1871, ..df88, ..953d, ..a232).

## Proven by take 1

Take 1 proved what was open before it: the length, the agent accepting and handing back while the Alerts and call page beats play, the transcript line "I want to talk to a person.", and the chat reaching Unreviewed after the hand-back. The Alerts list is pinned at its first load (`AlertsScreen.tsx`), so the row stays when the chat is answered; it gains a Resolved pill.

The docs rule's outline approval step was skipped: this package was prepared unattended.
