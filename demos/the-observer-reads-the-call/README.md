# the-observer-reads-the-call: The observer reads the call

> Changed 2026-12-06 (branch feat/tr-observers), so parts below are out of date: the observer now starts with the stack in both model profiles (no compose profile), mounts the `ant` login read-only under cloud, keeps its day spend cap across restarts, runs the guard, and runs a post-call reviewer. `SignalOnly` is gone: an intervention is a proposal that call-state applies only when `OBSERVER_INTERVENTIONS` (call-state env, default empty) lists its kind and a fresh signal backs it. `end` and `redirect` no longer exist. Explain shows which observer saw each line. Re-check the tables below before recording.

> Status: written, not recorded, not run live. The spec checks the observer end to end before it films anything. It needs the `observer` compose profile running with model access: see "Before recording".

A calm caller and an upset caller, seen from the supervisor's screen. The calm chat raises no alert. The upset chat raises a "Needs attention" alert on Alerts while it is live, and the call stays live. After the call the alert is gone and the Quality review lists no signals. 28 lines, one seat on camera, about 3 minutes.

It replaces the plan's CX22 story for now. The coach note and the Langfuse scores that story needs do not exist on main ([an-upset-caller-is-coached](../an-upset-caller-is-coached/README.md), "Blocked by code"). This one claims only what the supervisor's screen shows.

## What the observer does on main

| Piece | What the code does | Where |
|---|---|---|
| Reads each caller line | The service polls call-state's masked feed and asks a model for a mood: calm, frustrated, angry or distressed | `synapse/control/service.py`, `observers.py` |
| Records it | One signal per turn on call-state, newest per call and name. Text is never kept | `callstate/signals.py` |
| Shows it | `/alerts` lists a live call whose newest sentiment is not calm (or whose newest quality is weak) as "Needs attention, See the call for details". Neither the mood nor the cause is on screen | `callstate/staff_monitor.py`, `features/alerts/messages.ts` |
| Acts on the call | No. `SignalOnly` drops interventions and verdicts, and the guard is off in this service. Nothing locks or ends the call, and nothing reads a coach note | `control/__main__.py`, `service.py` |
| Scores in Langfuse | No. Scores stay in memory and no code sends them | `service.py`, `scores.py` |
| After the call | The alert filters on live calls, so it goes. The Quality review's signals list is always empty | `staff_monitor.py`, `console/reviews_api.py` |

## Beats

| Time | Beat | Proof on screen |
|---|---|---|
| tbd | Open | Alerts, "No alerts right now" |
| tbd | A calm caller | Live wall row, live; the chat's page with the question and the answer; Alerts still empty |
| tbd | An upset caller | The second chat on the wall; the caller's "fed up" line and "unacceptable" line on the transcript |
| tbd | The alert | A moment later, Alerts: one row, "Needs attention", "See the call for details" (no mood named); Open call; State "Live", the assistant's replies |
| tbd | Afterwards | "Chat ended"; Alerts empty again; Quality, the call, "No signals on this call." |
| tbd | Limits | The last two lines, on the Quality page |

No chapter cards, title cards or chips: one continuous page. The covered functions are SV9 (Alerts) and SV2 (call page), and the observer's alert path (CX22's honest part).

## Seats

| Seat | Login | On camera |
|---|---|---|
| Supervisor console | supervisor (`demo-sup-1`) | yes |
| Customer page | none | no: three chats on "Branch hours and fees", typed lines |

## How reliable is the upset reading

- The caller's words are fixed text, sent by the spec as typed chat lines. No speech to text sits between them and the observer, unlike the `DEMO_SET=upset` WAV lines of the older demo.
- The mood is still a model reading. The alert needs the newest reading to be frustrated, angry or distressed, which is a lower bar than the old story's coach rule. The three lines escalate on purpose and the last one is the strongest, because the newest reading wins.
- No hit rate is measured. The spec does not trust it: before filming it runs one probe chat with the same lines and refuses unless call-state holds an `observer_frustrated` alert for it. If the probe passes, the take usually passes, but the model can read a take differently.
- The calm side has no assertion that the observer read the chat (no API shows the mood). A "Needs attention" row for the calm chat can also come from a weak-quality signal, which looks identical on screen. The spec refuses a take with any alert on the calm chat.

## Before recording

1. Start the observer service. `stack.sh up` never does. It must have a model login and the `observer-client` certificate under mTLS (`deploy/compose.mtls.yaml`).
2. As of main `40dff12c` the `observer` service in `deploy/compose.yaml` mounts no `~/.config/anthropic`, but `roles.observer` uses the `anthropic-login` provider. Without a login every reading fails, and the probe fails. The worker's three mounts (login, `providers.toml`, `results/providers`) are the model.
3. Approve the opening-hours document (`guide-opening-hours-contact`, for Everyone), as for everyday-requests, so the calm answer is grounded. A weak answer can raise a quality alert.
4. No live call and no open alert. The spec checks both and refuses otherwise.
5. `OBSERVER_SPEND_CAP_USD` (default 2) covers about two dozen readings. Stop the observer after the take and book the spend.
6. Narration clips: `scripts/demo_narration.sh the-observer-reads-the-call`.

Shared Langfuse: this demo never opens it.

## Run

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
PKI_DIR=$PWD/.pki/live/agent-client scripts/demo_narration.sh the-observer-reads-the-call
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md \
  perl -e 'alarm 1200; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/the-observer-reads-the-call.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $DEMO_OUT/the-observer-reads-the-call
node scripts/demo_narrated_mux.mjs $DEMO_OUT/the-observer-reads-the-call $DEMO_OUT/the-observer-reads-the-call/supervisor.webm $DEMO_OUT/the-observer-reads-the-call/the-observer-reads-the-call-demo.mp4
node demos/player/review/stage.ts the-observer-reads-the-call $DEMO_OUT/the-observer-reads-the-call/the-observer-reads-the-call-demo.mp4
```

Live only: there is no fixture path.

## State changed and cleanup

| Change | Lasts | Cleanup |
|---|---|---|
| Three chat records (the probe, the calm chat, the upset chat) | For good | None |
| Model calls: the chats' replies and the observer's readings | | Book them in the demo spend ledger |
| Observer signals on call-state | With the calls | None |
| Audit rows: call pages read, one review opened | For good | None |
| The observer service running | Until stopped | Owner step: stop it |

No score is saved and no setting is changed.

## What it does not show

- The mood itself, per-turn scores, behaviour scores (policy, grounding, progress) or flags: no screen shows them.
- Langfuse scores or a coach note: neither exists on main. The merged-soon coach notes and approvals are not shown.
- A lock or an end: the observer does none on main.

## Takes

| Run | Result |
|---|---|
| None | Not recorded yet. |
