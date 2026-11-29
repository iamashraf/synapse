# A quiet caller

> Status: authored 2026-11-28, not recorded yet. No live dry run. OWNER-DEPENDENT: needs a short-timeout line bound for the take. See Owner steps.

A caller calls and says nothing. The assistant greets them, waits, then says a fixed goodbye and ends the call. The call does not end in silence.

Plan row CX20. Function id VO5 (the fixed line `LAPSE`). Estimated length 0:45 with a 20 s start-step timeout.

## Seats

| Seat | Who | Video |
|---|---|---|
| customer | Caller page, no caller id, a silent microphone | `customer.webm` + `call-audio-customer.webm` |

No supervisor seat: the plan row has none. The spec checks the transcript and the path through the console API, off screen.

## Chapters (planned)

| Chapter | Seat | On screen and heard |
|---|---|---|
| Open | customer | Title cards |
| 1 A silent call | customer | The line, Call us, "On a call" with the timer, the greeting, silence, "I haven't heard from you, so I'm going to end the call now. Goodbye.", "Call ended" |

The spec asserts: the start step's timeout and its line-less end step (preflight), the greeting, the goodbye text, no caller turn, only those two assistant lines, the call ended by call-state with a `timeout` move in its path, and "Call ended" on the caller page.

## How it works (from code)

- Each flow step has `timeout_s`. A caller turn restarts it (`synapse/flow/machine.py` `turn`).
- When it fires on a step whose `timeout` edge goes to an `end` step with no line, the worker says `LAPSE` first (`synapse/workers/flow_direct.py` `LAPSE_EVENTS`), then the end step closes the call.
- There is no "Are you still there?" prompt: no code emits one.

## What it does not show

- An idle prompt before the goodbye. There is none.
- The shipped lines' real wait. Every shipped start step waits 1800 s; the demo uses a line bound to a short-timeout version for the take.
- A silent caller on a chat. Chat has its own idle limits (10 min idle, 30 min total).

## State needed

- The live demo stack (`STACK_DEMO=1`).
- One caller-page line bound to a flow version whose start step has `timeout_s` of at most 40 (`DEMO_QUIET_MAX_S`), with its `timeout` edge into an `end` step that has no line. The spec reads this through `/api/lines` and `/api/flows/<flow>/versions/<version>` and refuses otherwise.
- No live call on the stack (the spec checks).

## Caller lines

None. The mixer's microphone carries silence; no WAV is played.

## Owner steps

1. As admin, in Flows: open the latest version of `general_line` (the line "Branch hours and fees"), set the `front` step's timeout to 20 s, and publish it through the gate as a new version. Do not edit files in `flows/` by hand.
2. In Lines, bind "Branch hours and fees" to that version. Note the version it had before.
3. Run the take with `DEMO_QUIET_LINE=general`.
4. Right after the take, bind "Branch hours and fees" back to the version noted in step 2. Every caller on that line waits only 20 s while it is bound.
5. Take order (plan batch B2): with the no-caller calls, serial with every other take, since the binding is global.

## State it changes and cleanup

| Change | Lasts | Cleanup |
|---|---|---|
| A new `general_line` version | For good (append-only) | None. Leave it unbound |
| The line binding | Until restored | Owner step 4 |
| One voice call record and audit rows | For good | None |
| Model calls | None expected: the caller never speaks | |

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/quiet-caller
scripts/demo_narration.sh quiet-caller
cd e2e && DEMO_CONFIRM=1 DEMO_QUIET_LINE=general DEMO_ROSTER=$PWD/../secrets/demo-roster.md perl -e 'alarm 600; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/quiet-caller.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D demos/quiet-caller/quiet-caller-demo.mp4 --seat customer=$D/customer.webm,$D/call-audio-customer.webm
python3 scripts/check_demo_assets.py
```

There is no fixture run: the caller page has no fixture for a voice call.

## Before recording

UNVERIFIED from source:

- That the flow editor can set a step's timeout, and that the gate passes the changed version. The model allows 5 to 1800 s on an agent step (`synapse/flow/model.py`).
- What the caller page shows when the worker ends the room. It has a lost-then-rejoin path (`transport/realTransport.ts` `onLost`): "Connection lost" may flash before "Call ended". The narration names only "Call ended".
- That the deadline counts from the call's start (the step entry), so the goodbye comes about `timeout_s` after the call goes live, not after the greeting ends.
- The `/api/flows/<flow>/versions/<version>` graph shape (`synapse/flow/graphview.py`: nodes carry `timeout_s`; edges carry `from`, `event`, `to` and an optional `line`).

## Takes

| Run | Result |
|---|---|
| none | not recorded yet |
