# Synapse end-to-end tests

Playwright tests that place spoken calls against the running stack. A muted Chromium speaks wav files made by the stack's own text-to-speech. The real microphone and speakers are never used.

## Needs

- The stack running in the test posture with the demo layer: `STACK_DEMO=1 scripts/stack.sh up --test` from the repo root. The suite's customers C1001 and C1002 exist once `scripts/seed bank` has run. Their random PINs are in `.secrets/seed/bank/bank.env` (written by `scripts/seed_bank.sh`), which `creds()` reads.
- Without the demo layer, use `scripts/stack.sh up --test`. Plain `up` is the product posture and has no bank-reset route, so the suite stops with "start the stack with scripts/stack.sh up --test".
- The bank-reset token is the file `.secrets/callstate/test_reset_token`, made by `stack.sh up` or `ensure-secrets`. A plain `up` afterwards recreates call-state without the posture.
- `up` rebuilds `synapse-app` (cached) when its `synapse.src` label differs from `scripts/app_src_id.sh`, the hash of the files the Dockerfile copies (uncommitted edits included). It prints one line when it does, and removes no image. The other two images still need `scripts/build_images.sh`.
- Node and `sqlite3` on the Mac.
- Playwright's Chromium build 1254 in `~/Library/Caches/ms-playwright`.

## Run

```sh
cd e2e
npm ci --ignore-scripts   # only when node_modules is missing
npx playwright test
```

A full run places 35 calls:

- 7 spoken: 1 lost-card, 3 memory recall, 3 one-session (a verified handoff, a paused yes, a paused sentence)
- 1 keypad
- 4 silent-microphone: two silent 25 s calls, one with Chrome's fake capture device, and one negative control. Nothing is spoken. The fake-device call's sent track must show real audio (packets/s, bytes/s and source energy above floors a silent source cannot reach). The server's active-speaker count is recorded, not asserted
- 2 outsider (nothing spoken)
- 10 dispatch burst that only hear the greeting
- 11 from the limit test: 10 until the 20 per 60 s limit refuses the next, plus 1 after the wait

The greeting is fixed text, so Claude requests come only from the 7 spoken calls (several each), the summary for the verified tab-close call, and the fake-tone call if Whisper hears the tone as speech. Do not add live calls without changing this list.

Projects, set in `playwright.config.mjs`:

- `helpers`: `tests/lib.spec.mjs` only. Needs no stack and places no call: `npx playwright test tests/lib.spec.mjs`.
- `bank-reset`: checks the stack is up (`scripts/stack.sh status`), then resets the bank. Its teardown, `bank-reset-after`, resets it again after the run.
- `demo1`: `demo-1.spec.mjs` (a call shown live on the console wall, masked, with an end reason) and `demo-1-streaming.spec.mjs` (the transcript streams line by line to the open detail page). Needs the stack with the `console` service. Each makes a supervisor with `lib/add-user.py` and disables it at the end. Run alone: `npx playwright test --project=demo1` (with `STACK_MTLS=1` on an mTLS stack).
- `live`: every other spec except the demo-1 ones, after `bank-reset`. `one-session.spec.mjs` resets the bank itself first, because the lost-card spec has already frozen the debit card.

There are no retries: investigate a flaky check, do not rerun it.

## First-speech measurement

`first-speech.mjs` measures how soon the agent speaks. It is a standalone script, not a spec, so it is not in the suite's call count. It places about 4 turns per call (a content question, a yes/no, a verified tool turn, a paused line) and makes live Claude requests.

```sh
node first-speech.mjs --label before [--calls 10]   # 10 calls by default
node first-speech.mjs --label after
node first-speech.mjs --compare results/first-speech/<before>.json results/first-speech/<after>.json
```

- Needs the stack up in the test posture. It resets the bank first, as the suite does.
- Checks the greeting gap and each turn's time to first agent audio against `THRESHOLDS` (`lib/first-speech.mjs`), plus no hang (8 s) and no cut-in on the paused line.
- A 1-minute load average above 4, or too few turns, makes the run inconclusive.
- Writes `results/first-speech/<label>-<UTC time>.json` with every turn, the server-side p50 split (best effort) and the compose settings that matter. The `SPEECH_*` values (endpointing, digit pace, filler variants and delay) are in its `environment`. The digits turn is not measured: no voice step asks for digits yet.
- Exit codes: 0 pass, 1 fail, 2 inconclusive or a setup error. `--compare` fails on more cut-ins, a slower content p50, or a slow-tool answerGap p50 more than 1.2 s later (one filler line).
- `--slow-s N` adds a slow-tool turn (a prime turn that hands off to the card team, then "Which cards do I have?"). Start the stack with `TEST_READ_DELAY=N scripts/stack.sh up --test`: call-state then answers bank reads N s late (test posture only, refused otherwise). A filler is any agent audio that starts before the tool returns. The turn is gated on `answerGap` (first audio at or after it, filler excluded), reported as the time past N. `fillerFired` is reported, not gated.

## State

- The bank is durable (SQLite in call-state's `/state` volume), so a restart keeps it. The suite resets it before and after the live specs with `POST /test/reset_bank` (header `X-Test-Reset-Token`, read from the token file by the helper, never printed). That route exists only in the test posture. The reset ends every call and writes one `bank reset` audit row. The audit file and memory are kept.
- At the start of each run the setup test deletes the memory rows of its own customer `C1002` with the host's `sqlite3` (5 s busy timeout). It checks that none remain and that other customers' row counts are unchanged. The teardown leaves the rows: the next setup clears them.
- The memory spec picks the place and weekday least recently used in `C1002`'s rows. After the clear, the only `C1002` rows are this run's, so a reply that names the expected day and no other (`namesOnlyDay`, a hard assertion) proves it came from this run's call 1. The unverified control call says the same plain words ("Please check my earlier calls") and the service must still refuse it.
- `scripts/scratch_reset --confirm scratch-reset` then `up` is the only full clean-up. It wipes every Synapse volume (not Langfuse).

## Retired spike checks

The three spike runners (`spikes/smoke`, `spikes/dispatch`, `spikes/voice`) started their own servers and were removed. This table says where each of their checks went. The last four rows are checks the suite gained that no spike had. `tests/lib.spec.mjs` fails if a `moved` row names text that is not a test title or `test.step` name in its spec, or if that spec skips a test (`test.skip`, `test.fixme`, `.skip(`).

| Spike check | Status | Now checked by |
|---|---|---|
| S1 smoke and voice: browser connected over MoQ (quic flag, server log line "participant uses quic media", Chromium UDP to 9990 and none to 9982/9983) | deferred | Piece 13 re-adds these four assertions with the transport set to `moq`. Piece 1 publishes only the WebRTC ports. `lost-card.spec.mjs` step 1 asserts `webrtc` meanwhile |
| S1b smoke: the runner's other MoQ assertions | deferred | Moved to piece 13 with S1, because they only hold when the transport is `moq` |
| S2 smoke: front-door agent joined | moved | `tests/keypad.spec.mjs` :: call connected and the front-door agent joined |
| S3 smoke: wrong PIN shows refused, call stays unverified | moved | `tests/keypad.spec.mjs` :: wrong PIN refused |
| S4 smoke: keypad verify succeeded | moved | `tests/keypad.spec.mjs` :: right PIN verified |
| S5 smoke: inputs cleared after each Verify click | moved | `tests/keypad.spec.mjs` :: inputs cleared |
| S6 smoke: hang-up ended the call | moved | `tests/keypad.spec.mjs` :: hang-up ends the call |
| S7 smoke: no PIN or token in any log or console | moved | `tests/keypad.spec.mjs` :: no PIN or token leaks |
| S7b smoke: worker token in no log | moved | The worker token leaves call-state in dispatch metadata, to LiveKit and the workers, so no one can promise it is in no log. Piece 2's tests cover trace spans, not container logs. `secretHits` now reports any `worker_token` key with a value in the container logs, saved stack logs or audit file: `tests/keypad.spec.mjs` :: 6 no PIN or token leaks (and no worker_token value); `tests/lost-card.spec.mjs` :: 10 no PIN, token or worker_token value in logs, audit or console |
| S8 smoke: off-loopback sockets per process | moved | Chromium's own sockets: `lost-card.spec.mjs` step 11 writes `chrome-sockets.txt`, counted and not failed. Servers: `tests/dispatch.spec.mjs` :: every published port is on loopback |
| S9 smoke: ports free after teardown | dropped | Not a Playwright test: `STACK_CONFIRM_DESTROY=1 scripts/stack.sh down` waits until its five ports are free and fails otherwise; piece 3 Task 6 checks with `lsof` |
| D1 dispatch: both workers register and answer on their health ports | moved | `tests/dispatch.spec.mjs` :: every service is healthy |
| D2 dispatch Q1: `POST /calls` brings an agent into the room | moved | `tests/dispatch.spec.mjs` :: no dispatch is dropped |
| D3 dispatch Q2: handoff to `lost_card` is joined within the service timeout (audit `handoff` to `joined` row at most `HANDOFF_TIMEOUT` plus 1 s), front door leaves | moved | The mechanism changed in piece 4: there is one agent participant and no second worker joins. The in-session handoff writes a `handoff allowed lost_card` row (the request) then a `joined allowed lost_card` row (the new agent's commit), and the join must follow within the service's handoff timeout plus 1 s. The page's agent attribute must show `front_door` then `lost_card`, and the page must see one agent participant for the whole call: `tests/lost-card.spec.mjs` :: 4 handoff to lost_card inside the session |
| D4 repro: no dropped dispatch shortly after workers start | moved | `tests/dispatch.spec.mjs` :: no dispatch is dropped |
| V1 voice: utterance transcribed, handoff, specialist greeted, unverified freeze refused, keypad verified, freeze allowed in order request, confirm, freeze, hang-up, memory saved, PIN not in memory, no PIN or token in logs | moved | Steps 1 to 11 of `tests/lost-card.spec.mjs` (piece 1 Task 5); bank state is read from audit rows with card ids, not from the bank. Last step: `tests/lost-card.spec.mjs` :: 10 no PIN, token or worker_token value in logs, audit or console |
| New: refusal past the call limit, with audit reason (spikes had none) | moved | `tests/dispatch.spec.mjs` :: refusal audited with reason rate_limit |
| New: a call create without an Origin header is refused (spikes had none) | moved | `tests/dispatch.spec.mjs` :: no Origin: refused before the rate limit |
| New: a request with a Host that is not on the allow-list gets 403 forbidden, the allowed Host gets 200 (spikes had none) | moved | `tests/dispatch.spec.mjs` :: DNS-rebinding guard: a Host that is not on the allow-list is refused |
| New: caller_joined audit row (spikes had none) | moved | `tests/keypad.spec.mjs` :: caller_joined |


## Output

Everything goes under `results/e2e/`:

- `report/`: the HTML report, with the reply delays and the transcript attached.
- `last-call-<name>.json` (`verified-handoff`, `paused-yes`, `paused-sentence`): the one-session calls' turns, reply delays, audio spans and `turn_metrics`. `REPLY_BOUNDS` in `lib/flow.mjs` bounds reply delays per kind of turn: each kind's median in a call must stay under the measured p90 plus 25%. The 1.5 s target is not asserted.
- `last-call.json`: the last spoken call's turns, agent states, active agent, agent audio spans, `turn_metrics` log lines and transcript.
- `agent-network.txt`: every destination the `agent` containers connected to during the spoken call, and the names, ports and resolvers it was checked against. Each allowed destination is an exact `address:port` pair (LiveKit 9980, call-state 8800, memory 8801, text-to-speech 8712, the host's speech-to-text 8711, Anthropic 443). Port 53 is allowed only to the container's own resolver. A call-state address from before a call-state restart is allowed on call-state's port, compose subnet only. Sockets are polled once a second, so a connection shorter than a poll is not seen.
- `calls-placed.txt` (in each run folder): distinct calls with an allowed `caller_joined` audit row since the run began. A call nobody joined is not counted. JSON files are redacted inside strings only, and a file that is not valid JSON is not saved.
- `console-silent-mic.log`, `console.log` (PIN, call tokens and ICE passwords blanked), `chrome-sockets.txt`, `outsider-displacement.log`, and `wav/` (the caller's lines, made once per run).

The throwaway Chromium profile is scanned for secrets, then deleted at the end of each run.

After the bank reset, the teardown copies this run's files above, plus `scripts/stack.sh logs <service>` for every service (PINs blanked), to `results/e2e/runs/<UTC time>/`. It fails if the copy holds a PIN or a `worker_token` value. The run's summary (counts, wall time, each test's status) is written to `playwright-summary.txt` in that folder. The 20 newest run folders are kept. `results/` is gitignored.

## Known gaps

- Fillers: every tool call is faster than the 0.6 s filler delay, so no filler fires in the lost-card call. Its check is marked `vacuous` (annotation and a printed line) and the feature is unproven end to end. Unit tests cover it.
- Typed text and the second participant (lost-card steps 5b and 5c) prove the combined outcome only: nothing came of it. A unit test guards each setting alone: `test_room_input_is_the_callers_audio_only` and `test_the_sdk_default_registers_the_channels_and_ours_registers_none` (no text input), `test_a_second_participant_is_not_linked_as_the_caller` (identity and kind), `test_room_token_grants_only_what_the_call_page_uses` (no data publishing).
- A leaked caller token joins as the caller. The outsider spec records it as a `known-limit` and asserts what limits it.

## Engine parity run (direct vs langgraph)

`parity-live.mjs` places 5 scripted spoken calls on whichever engine the stack runs, so two passes make 10 calls. The scenarios are `content`, `verified-tool`, `handoff`, `freeze-yes-back` (freeze, hand-back, one more turn) and `freeze-no`. Each call records the flow moves (worker log), the tool calls (call-state audit rows), the agent's lines and the reply delay.

It makes live Claude requests, capped at 2 USD for both passes (11 spoken turns a pass, so the cap is tight). The guard stops before a call that would pass the cap, and the report then lists the missing scenarios and is inconclusive. Raising the cap is the owner's call.

1. Offline first: `.venv/bin/python -m pytest tests/test_flow_engine_parity.py tests/test_flow_engine_conformance.py tests/test_flow_engine_langgraph.py` and `node --test e2e/tests/parity.test.mjs`. A dry run (`node parity-live.mjs --engine direct`, no `--live`) uses a fake driver and spends nothing.
2. Stack up with `scripts/stack.sh up --test`, host `ant` login valid, load1 at most 4, no other live run going (each call resets the bank).
3. Direct pass: recreate the agent service with `FLOW_ENGINE=direct` (the compose default is `langgraph`). Run `node parity-live.mjs --engine direct --live`.
4. Recreate the agent service with `FLOW_ENGINE=langgraph` (additive only: recreate `agent`, never down or prune the shared podman). The script refuses when the worker's env does not match `--engine`.
5. Langgraph pass: `node parity-live.mjs --engine langgraph --live`. It reads the direct pass's spend from `results/parity/direct.json` and refuses without it, so the 2 USD cap holds across both.
6. `node parity-live.mjs --report results/parity/direct.json results/parity/langgraph.json` writes `results/parity/report-<time>.md`. Put the engine back to `langgraph` after.

A **mismatch** is a different flow step sequence or tool-call sequence, a hold (`via hold` in the worker log), or a turn with no reply. Wording is model text and is a note only. Latency uses the W5 limit (langgraph median reply delay at most 50 ms over direct). A mismatch on one scenario can be model variance, so rerun that scenario before blaming an engine. Exit 0 pass, 1 mismatch, 2 setup error or inconclusive. Barge-in and the error path are covered offline only: a live caller cannot cut in at a chosen character, and the bank cannot be made to fail.

