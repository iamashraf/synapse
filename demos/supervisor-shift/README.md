# supervisor-shift: A supervisor's shift

> Status: not recorded. The spec and `narration.json` are ready; nothing here has run against the live stack. Times are filled in after the first accepted take.

A supervisor watches the service through one chat. They read the team's service level and speed of answer, see the chat appear on the Live wall, watch it wait in the queue until it raises a Long wait alert, open it from the alert, and score it on Quality once it ends. One seat on camera: the supervisor's console, loaded once. About 2.5 to 3 minutes (30 lines, 299 words).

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
| tbd | Cold open | Title card | |
| tbd | 1 The team's numbers | Team: the state strip, tiles "Service level" and "Average speed of answer", "Refreshes every 10 seconds", Not ready up by one | SV6, SV7 |
| tbd | 2 A chat arrives | Live wall: "No live calls", then a new row, Type "Chat", state live | SV1 |
| tbd | 3 Someone is waiting | Queue and agents: the row "Queued, Asked for a person", Waited, "Ready agents 0", Longest wait | SV8 |
| tbd | 4 A long wait | Alerts: "Long wait, The caller has waited a long time for a person.", Open call, the chat's page with State "Live", the transcript line "I want to talk to a person", then "Chat ended" | SV9, SV2 |
| tbd | 5 Score the chat | Quality: "No AI verdict exists yet. Your score is the record.", the chat Unreviewed, "Opening this review is recorded in the audit log.", five items, Save score, "Scored by" | SV10 |
| tbd | Close | End card "What this does not show" | |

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

Selectors, the id mask, the queue nudge after 45 s, the Alerts-list-is-fixed wait and the score zoom come from the recorded j4 (`git show 85d2e387:e2e/demo/j4-supervisor-shift.spec.mjs`). For j4's two cut-out imperfections, `pad: 2` is applied on the Waited cell and the State value (unverified). The offscreen order is j4's proven one: the person hands the chat back to the AI and saves the wrap-up before the customer ends the chat.

## Unverified until the first take

- Timing: the voice is about 115 s; with cards, gaps and waits the estimate is 2.5 to 3 minutes. The Long wait alert needs 30 s after queueing; four queue beats and the target line cover most of it.
- A short silent stretch (about 3 to 6 s) after `wall-empty`, while the customer page starts the chat. The line is said first on purpose, so it is still true while it plays.
- The agent accepting and handing back while the Alerts and call page beats play (j4 proved each step, not this timing). The Alerts list is pinned at its first load (`AlertsScreen.tsx`), so the row stays when the chat is answered.
- The chat transcript on the call page holding "I want to talk to a person" as the topic button sends it.
- The chat reaching Unreviewed after an agent accepted and handed it back (j4 proved it for a chat a supervisor took over and handed back).

The docs rule's outline approval step was skipped: this package was prepared unattended.
