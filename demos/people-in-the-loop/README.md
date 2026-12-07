# People in the loop

> Status: not recorded, no live dry run. The graph wiring (B2b) is not merged, and gaps remain after it (see below).

Shows where a person steps into an AI call. The flow design puts a person on the replacement order and none on the freeze. Also: approving a paused action, taking an offered call, and supervising it. Each act ends on the record: call page, Explain, queue and Audit log.

## Seats

| Seat | Login | On camera |
|---|---|---|
| customer | caller page, Ana Demo (C2001) | `customer.webm` |
| approver | `demo-sup-1` | Approvals and the call page |
| dispute | caller page | the unrecognised debit |
| agent | `demo-agent-1` | the desk: offer, Decline |
| second | `demo-agent-2` | the desk: missed offer |
| queue | `demo-sup-1` | Queue and agents |
| waiting | caller page | wait, then carry on |
| handler | `demo-agent-1` | the desk: voice call |
| supervisor | `demo-sup-1` | `supervisor.webm` + `call-audio-supervisor.webm` |

## Chapters (planned)

| Chapter | On screen |
|---|---|
| 1 The graph stops | Chat verify, replacement asked, hold line |
| 2 Reject | What the reviewer sees, Reject, customer told it was not approved |
| 3 Approve | Second request, Approve, read-back, yes, ordered |
| 4 Freeze | No review: read-back at once, yes, path and Explain |
| 5 Unrecognised debit | "$10,000" on Dispute a charge, waits for a person |
| 6, 7 Offers | Decline; the next agent misses and goes Not ready |
| 8, 9 Nobody free | Queued row, waiting notice, "Carry on, please." |
| 10 Voice call | Offer, Accept, Join audio |
| 11 Supervisor | Live wall, Listen in, Whisper, Take over, Hand back to AI |
| 12 Record | Path, Explain, trace link, Audit log, Call routing |

Reject comes first, so one call shows both decisions. The freeze comes last because it moves the call to `general_line`.

## Calls and lines

All calls run on the graph engine when `FLOW_EXEC=graph`.

| Call | Line | Flow |
|---|---|---|
| order and freeze chat | Lost or stolen card | `demo_graph_flow` |
| unrecognised debit chat | Dispute a charge | `dispute_line` |
| waiting chat | Main line | `main_line` |
| voice call | Talk to a person | `person_line` |

## How a person is picked

- Round robin (`escalation/router.py` `pick_offers`): the Ready agent idle longest, with the queue's skills. The skill rule relaxes after a long wait.
- Decline keeps the agent Ready. A ring that runs out (20 s) sets Not ready. Neither is offered that call again (`escalation/machine.py` R5, R6).
- With no agent signed in, there is no queue at all (R1). The demo keeps two agents signed in and Away.

Not shown: Rules or Scored routing, transfer, after-hours, editing the card, a human voice.

## Dependencies and blockers

B2b is the graph wiring on `feat/tr-graphwire`. It is unmerged. `FLOW_EXEC=graph` needs the Postgres overlay (deploy commit `d44067ee3`).

| Step | Needs |
|---|---|
| 1 Record names the flow; pause at `order_review`; hold line | B2b (`1eafe00ef`) |
| 2, 3 `rejected` and `approved` resume the graph | B2b (`1eafe00ef`) |
| 2, 3 The order waits for a person | B2b (`359c30c69`, `deploy/review-rules.json`) |
| 4 Freeze confirm and handoff to `general_line` | B2b (`1eafe00ef`) |
| 4 Who decided, prompt and tool per node, in Explain's API | B2b (`359c30c69`, `CallExplain.graph`) |
| 5, 10 `handoff_human` and escalate steps on graph calls | B2b (`1eafe00ef`) |
| 11 Take over holds the graph; hand back goes on in the same thread | B2b (`359c30c69`, `tests/test_callstate_graph_hitl.py`) |
| 2, 3 Reviewer gives a reason | BLOCKER B-FEEDBACK: the decision has no text field |
| Gate a dispute with a review | BLOCKER B-DISPUTE: no model tool opens one, and `open_dispute` now refuses |
| Gate forget-me with a review | BLOCKER B-FORGET: no catalogue action to review. The caller's recorded yes is a confirm |
| 5 Case opened, reference said to the caller | FOLLOWUP lane (`followUpCaseOpened`) |
| Staff work the case and record the outcome | FOLLOWUP lane (`followUpStaffWorksCase`) |
| A later verified call hears the status | FOLLOWUP lane (`followUpCallerHearsStatus`) |
| 3 Review result on screen in Explain | BLOCKER B-REVIEW-ROW: `review_decide` is not in `EXPLAIN_ACTIONS`, and no screen renders the graph rows |
| 3, 12 Who decided, on screen per call | BLOCKER B-WHO: the "Why" dialog names nobody. The console's `approval.*` and `agent.*` audit rows name the actor but no call id |
| 7, 12 Offer and missed offer on the console | BLOCKER B-OFFER-AUDIT: only call-state's `escalation.move` rows and trace spans |
| Engine shown on screen | BLOCKER B-ENGINE |

The spec writes the blockers to `<case dir>/blockers.json` and never narrates them. The three FOLLOWUP functions are not called.

## State needed

- `build-a-graph-flow` ran: Lost or stolen card runs `demo_graph_flow`.
- `ESCALATION_HUMANS=1`, queue `general` open, ring 20 s, max wait 180 s.
- No live call, empty queue, no open approval, no agent signed in. Routing is Round robin. The spec checks these.
- Ana Demo's debit card is active and C2001 has no `card_orders` row. The caller page is the `STACK_DEMO=1` build.
- WAVs `person.wav` and `sup-whisper.wav`.

## Owner steps

1. Run `build-a-graph-flow` and `ai-agent-handles-a-call` first ([run order](../demo.md#run-order)).
2. Run this demo. It prints how to put "Lost or stolen card" back.
3. After `explain-and-operate`, do steps 5 and 6 of the [run order](../demo.md#run-order).

## State it changes and cleanup

| Change | Lasts | Cleanup |
|---|---|---|
| C2001's debit card frozen and a replacement ordered | For good | Erase C2001, then reseed ([reseed](../reseed-demo-callers.md)) |
| Three chats, one voice call, audit and approval rows | For good | None |
| Desk presence | Until changed | The spec ends the desks Offline |

`DEMO_STOP_BEFORE_YES=1` stops before each yes. Nothing is ordered or frozen and no reseed is needed.

No ID is spoken. Listen for card digits and mute them with `--mute A-B`.

## Model spend

Estimate, not measured: about $0.04 per run (claude-haiku-5-5, about $0.0005 per request). Book $0.08.

| Call | Requests (agent, observers, post-call) |
|---|---|
| order and freeze chat, about 7 caller turns | 10 + 21 + 3 |
| dispute chat, 1 turn | 1 + 3 + 3 |
| waiting chat, 3 turns | 2 + 9 + 3 |
| voice call, 1 turn before the person | 2 + 3 + 3 |

Nothing is spent while a person holds the call. Local profile: every role is Ollama, $0.

The spec books $0.08 with `spend_gate.py` before its first page load and refuses if the gate does. Ledger: `$DEMO_SPEND_LEDGER`, else `~/notes/synapse/sdd/reports/demo-spend.md`.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/people-in-the-loop
DEMO_SET=person PKI_DIR=<main repo>/.pki/live/agent-client scripts/demo_caller_wavs.sh $DEMO_OUT/wav-person
scripts/demo_narration.sh people-in-the-loop
cd e2e && DEMO_CONFIRM=1 DEMO_CALLERS=<main repo>/.secrets/demo/seed-callers.env DEMO_ROSTER=<main repo>/secrets/demo-roster.md \
  perl -e 'alarm 1800; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/people-in-the-loop.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D demos/people-in-the-loop/people-in-the-loop-demo.mp4 \
  --seat customer=$D/customer.webm --seat approver=$D/approver.webm --seat dispute=$D/dispute.webm --seat agent=$D/agent.webm --seat second=$D/second.webm \
  --seat queue=$D/queue.webm --seat waiting=$D/waiting.webm --seat handler=$D/handler.webm \
  --seat supervisor=$D/supervisor.webm,$D/call-audio-supervisor.webm
python3 scripts/check_demo_assets.py
```

## Before recording

- Do not record until B2b is deployed.
- Unverified live: the hold line in chat, whether the front door hands the debit to a person, Approvals Reject, the whisper after Listen in, the Audit action filter, the Open trace link.

## Takes

| Run | Result |
|---|---|
| none | not recorded |
