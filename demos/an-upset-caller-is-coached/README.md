# An upset caller is coached

> Changed 2026-12-06 (branch feat/tr-observers), so parts below are out of date: the observer now starts with the stack in both model profiles (no compose profile), mounts the `ant` login read-only under cloud, keeps its day spend cap across restarts, runs the guard, and runs a post-call reviewer. `SignalOnly` is gone: an intervention is a proposal that call-state applies only when `OBSERVER_INTERVENTIONS` (call-state env, default empty) lists its kind and a fresh signal backs it. `end` and `redirect` no longer exist. Explain shows which observer saw each line. Re-check the tables below before recording.

> Status: CONDITIONAL, not recorded, and blocked by code on main. The spec refuses until the owner's live check passes (`DEMO_OBSERVER_CHECKED=1`). Read "Blocked by code" first.

What main shows today is the [the-observer-reads-the-call](../the-observer-reads-the-call/README.md) demo (a live alert on Alerts, no coach note, no Langfuse score). This package waits for the coach note and the score sink.

The plan's promise: an upset caller's lines are scored by the observer, which gives the AI a fixed coach note, and Langfuse shows it. The video would show a test call's transcript on the supervisor's call page, then the call's Langfuse session with the observer's sentiment score and a coach intervention score. About 1:15, 11 lines, two seats.

## Blocked by code

Read on main `716f5687`, nothing run. The observer service as started by the `observer` profile cannot produce what this demo narrates:

| Piece | What the code does | Where |
|---|---|---|
| Coach note to the AI | `SignalOnly.post_intervention` returns False: no intervention leaves the service. Nothing in `synapse/workers` or `synapse/callstate` reads an intervention or a coach note | `synapse/control/__main__.py`, `service.py` |
| Scores to Langfuse | The observer sends no scores. Each signal it posts to call-state is forwarded as a categorical `observer.sentiment` / `observer.quality` / `observer.guard_risk` score on the call's trace, using call-state's Langfuse key (none on the observer). Off when tracing is off or relayed | `callstate/scores.py`, `callstate/signals.py` |
| Observer spans | `trace.get_tracer("synapse.observer")` with no tracer provider set: `otel.setup` sets none, and `make_provider` is not called here. The spans go nowhere | `__main__.py`, `synapse/otel.py` |
| Model access | The `observer` service in `deploy/compose.yaml` passes no model login; `roles.observer` uses the `anthropic-login` provider | `deploy/compose.yaml`, `deploy/providers.toml` |
| What does show | `post_signal` stores the mood value (no text) on call-state. While the call is live, `/alerts` lists it as "Needs attention" / "See the call for details" | `callstate/signals.py`, `staff_monitor.py`, `features/alerts/messages.ts` |

Product changes this demo needs (not made here, not lib changes): a Langfuse score sink for the observer, a tracer provider for its spans (or scores keyed by the call's session), and a delivery path for coach interventions to the worker. After any of them, re-check every narration line against what the screen then shows.

Option, not authored: an "upset caller is flagged" demo on `/alerts` while the call is live. The supervisor guide says not to demo that echo, and it is neither Langfuse nor the call page, so it needs the owner's call.

## Seats

| Seat | Who | Video |
|---|---|---|
| caller | Customer page, a phone call on "Branch hours and fees", three WAV lines (synthetic voice) | Off camera, not used |
| supervisor | Console, `demo-sup-1`, the ended call's page | `supervisor.webm` |
| langfuse | Langfuse, `admin@synapse.local`, the call's session | `langfuse.webm` |

Nobody is verified, so nothing private is said or typed. Call and trace ids are masked as they enter the page.

## Chapters

| Time | Chapter | Seat | On screen | Function ids |
|---|---|---|---|---|
| tbd | Open | supervisor | Title card | |
| tbd | 1 The call | supervisor | The caller's turn naming a fee, the turn saying "fed up", the assistant's next reply | SV2 |
| tbd | 2 The scores | langfuse | `observer.sentiment` with an upset value (frustrated, angry or distressed), `supervisor.intervention` with `coach`, the end card | SV14 |

The spec asserts every narrated claim before it is filmed: the call ended, then (the gate, off camera) both score names on the call's Langfuse session. On camera: the two caller turns (`data-who="caller"`), an `agent` turn after them, an upset value and the word `coach` on the Langfuse page. If the gate fails, nothing is filmed.

## What it does not show

- The coach note's words (`synapse/interventions.py` `COACH_NOTES`) or whether the AI followed it.
- The guard verdict: the service runs with `guard=False`.
- The live "Needs attention" alert.
- Any figure for the observer's cost.

## Owner steps

1. Build the product changes in "Blocked by code". Without them the gate cannot pass.
2. Make the caller WAVs: `DEMO_SET=upset scripts/demo_caller_wavs.sh $DEMO_OUT/wav-upset` (set `PKI_DIR` as the other sets), writing `upset-fee.wav` ("I've been charged a fee again, and nobody has explained why."), `upset-fed-up.wav` ("This is the third time I've called. I'm really fed up.") and `upset-why.wav` ("Just tell me why you took my money."), into `$DEMO_OUT/wav-upset` (`DEMO_WAVS`). The lines escalate on purpose: a coach intervention needs an `angry` or `distressed` reading, or `frustrated` getting worse (`decide_mood`).
3. Start the one `observer` service (compose profile `observer`; `stack.sh up` never starts it). `scripts/stack.sh recreate observer` names it with the running stack's `STACK_DEMO` and `STACK_MTLS`; whether `recreate` starts a profile service other than `studio-assistant` is UNVERIFIED (`scripts/stack.sh` passes `--profile` for that one only). It needs `results/stack/staff_token`, the `observer-client` certificate under mTLS (`deploy/compose.mtls.yaml`) and `OBSERVER_SPEND_CAP_USD` (default 2).
4. Live check, once: one test call with an upset line, then open its Langfuse session and look for `observer.sentiment` and `supervisor.intervention`. If both show, set `DEMO_OBSERVER_CHECKED=1` for the take.
5. After the take: stop the observer service (the owner's step; it costs model credit on every caller turn) and note the spend in the demo spend ledger.
6. Shared Langfuse with sibling project: read only, never reset.

## State it changes and cleanup

| Change | Lasts | Cleanup |
|---|---|---|
| One phone call record | For good | None |
| Observer signals on call-state, and scores in Langfuse once wired | For good | None |
| Model calls: the call's turns and the observer's (per caller line) | | Book them in the demo spend ledger |
| The observer service running | Until stopped | Owner step 5 |

## Takes

| Run | Result |
|---|---|
| not recorded yet | |

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/an-upset-caller-is-coached
scripts/demo_narration.sh an-upset-caller-is-coached
cd e2e && DEMO_CONFIRM=1 DEMO_OBSERVER_CHECKED=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md \
  perl -e 'alarm 1200; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/an-upset-caller-is-coached.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D demos/an-upset-caller-is-coached/an-upset-caller-is-coached-demo.mp4 \
  --seat supervisor=$D/supervisor.webm --seat langfuse=$D/langfuse.webm
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` and `DEMO_LANGFUSE_PASSWORD_FILE` to the main checkout's files.

## Before recording: UNVERIFIED

- Everything in "Blocked by code": the gate fails on main by design.
- The Langfuse session URL `/project/synapse/sessions/<call id>`, and how Langfuse lays out scores: names and values found by text only.
- The observer's sentiment reaching an upset value for these WAV lines (a model reading), and a coach intervention at all: `control/supervisor.py` `decide_mood` coaches only on `angry` or `distressed`, or on `frustrated` with a worsening trend over the call, with a cooldown and a cap.
- The Langfuse value lookups: the spec finds the mood value and `coach` by text on the whole session page, so transcript text on that page could match. Scope them to the score's own element once the layout is known.
- Whisper's transcript keeping the words "fee" and "fed up".
- The "Branch hours and fees" line answering a fee complaint without a hand-off.
- The observer container reaching a model at all (no login in its compose service).
