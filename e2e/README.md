# Synapse end-to-end tests

Playwright tests that place spoken calls against the running stack. A muted Chromium speaks wav files made by the stack's own text-to-speech. The real microphone and speakers are never used.

## Needs

- The stack running: `scripts/stack.sh up` from the repo root.
- Node and `sqlite3` on the Mac.
- Playwright's Chromium build 1254 in `~/Library/Caches/ms-playwright`.

## Run

```sh
cd e2e
npm ci --ignore-scripts   # only when node_modules is missing
npx playwright test
```

A full run places 15 calls plus the limit test's calls (about `perWindow` minus the burst calls still in the window, plus 1 after the wait; at most 11 with the current 20 per 60 s): 4 spoken (1 lost-card, 3 memory recall) and 11 that only hear the greeting (1 keypad, 10 dispatch burst). The limit test's calls are never joined and are ended at once; each still makes the front door ask Claude for a greeting nobody hears (a known cost, fixed in piece 4). Each spoken call makes several Claude requests. Do not add live calls without changing this line.

Projects, set in `playwright.config.mjs`:

- `helpers`: `tests/lib.spec.mjs` only. Needs no stack and places no call: `npx playwright test tests/lib.spec.mjs`.
- `bank-reset`: checks the stack is up (`scripts/stack.sh status`), then resets the bank. `bank-reset-after` is its teardown and resets the bank again after the run.
- `live`: every other spec, after `bank-reset`.

No retries: a flaky check is investigated, not rerun.

## State

- The bank lives in the memory of `synapse-callstate-1`. The suite resets it before and after the live specs by restarting that container. The audit file is kept.
- Memory rows are never deleted. `C1002` memory belongs to the memory spec.
- The memory spec picks the place and weekday least recently used in `C1002`'s rows. For the first seven runs after a memory reset the weekday is in no earlier row, so naming it proves it came from this run; after that the weekday alone cannot tell rows apart and the call-id save, the recall `200` and the unverified control carry the proof. Other days the reply names are recorded as a known defect, not failed.
- `scripts/stack.sh reset --yes` then `up` is the only full clean-up. It also wipes every volume.

## Retired spike checks

The three spike runners (`spikes/smoke`, `spikes/dispatch`, `spikes/voice`) started their own servers and were removed in piece 3 Task 6 (see decision 0037). This table says where each of their checks went. The last three rows are checks the suite gained that no spike had. `tests/lib.spec.mjs` fails if a `moved` row names text that is not in its spec.

| Spike check | Status | Now checked by |
|---|---|---|
| S1 smoke and voice: browser connected over MoQ (quic flag, server log line "participant uses quic media", Chromium UDP to 9990 and none to 9982/9983) | deferred | Piece 13 re-adds these four assertions with the transport set to `moq`. Piece 1 publishes only the WebRTC ports. `lost-card.spec.mjs` step 1 asserts `webrtc` meanwhile |
| S1b smoke: the runner's other MoQ assertions | deferred | Moved to piece 13 with S1, because they only hold when the transport is `moq` |
| S2 smoke: front-door agent joined | moved | `tests/keypad.spec.mjs` :: call connected and the front-door agent joined |
| S3 smoke: wrong PIN shows refused, call stays unverified | moved | `tests/keypad.spec.mjs` :: wrong PIN refused |
| S4 smoke: keypad verify succeeded | moved | `tests/keypad.spec.mjs` :: right PIN verified |
| S5 smoke: inputs cleared after each Verify click | moved | `tests/keypad.spec.mjs` :: cleared |
| S6 smoke: hang-up ended the call | moved | `tests/keypad.spec.mjs` :: hang-up ends the call |
| S7 smoke: no PIN or token in any log or console | moved | `tests/keypad.spec.mjs` :: no PIN or token leaks |
| S7b smoke: worker token in no log | dropped | Not readable from outside the services. Piece 2's unit tests cover that it never leaves them. Reported to the owner |
| S8 smoke: off-loopback sockets per process | moved | Chromium's own sockets: `lost-card.spec.mjs` step 11 writes `chrome-sockets.txt`, counted and not failed. Servers: `tests/dispatch.spec.mjs` :: every published port is on loopback |
| S9 smoke: ports free after teardown | dropped | Not a Playwright test: `scripts/stack.sh down` waits until its five ports are free and fails otherwise; piece 3 Task 6 checks with `lsof` |
| D1 dispatch: both workers register and answer on their health ports | moved | `tests/dispatch.spec.mjs` :: every service is healthy |
| D2 dispatch Q1: `POST /calls` brings an agent into the room | moved | `tests/dispatch.spec.mjs` :: no dispatch is dropped |
| D3 dispatch Q2: handoff to `lost_card` is joined within the service timeout, front door leaves | moved | `tests/lost-card.spec.mjs` :: 4 handoff to lost_card |
| D4 repro: no dropped dispatch shortly after workers start | moved | `tests/dispatch.spec.mjs` :: no dispatch is dropped |
| V1 voice: utterance transcribed, handoff, specialist greeted, unverified freeze refused, keypad verified, freeze allowed in order request, confirm, freeze, hang-up, memory saved, PIN not in memory, no PIN or token in logs | moved | Steps 1 to 11 of `tests/lost-card.spec.mjs` (piece 1 Task 5); bank state is read from audit rows with card ids, not from the bank. Last step: `tests/lost-card.spec.mjs` :: 10 no PIN or token in logs, audit or console |
| New: refusal past the call limit, with audit reason (spikes had none) | moved | `tests/dispatch.spec.mjs` :: no create_call rate_limit refusal row in the audit |
| New: a call create without an Origin header is refused (spikes had none) | moved | `tests/dispatch.spec.mjs` :: no Origin: refused before the rate limit |
| New: a request with a Host that is not on the allow-list gets 403 forbidden, the allowed Host gets 200 (spikes had none) | moved | `tests/dispatch.spec.mjs` :: DNS-rebinding guard: a Host that is not on the allow-list is refused |
| New: caller_joined audit row (spikes had none) | moved | `tests/keypad.spec.mjs` :: caller_joined |

## Output

Everything goes under `results/e2e/`:

- `report/`: the HTML report, with the reply delays and the transcript attached.
- `last-call.json`: the last call's turns, agent states and transcript.
- `wav/`: the caller's lines, made once per run, with trailing silence cut.
- `console.log`: the browser console, with the PIN, call tokens and ICE passwords blanked out.
- `chrome-sockets.txt`: the browser's sockets during the call.

The throwaway Chromium profile is scanned for secrets, then deleted at the end of each run.

## Helpers

- `lib/caller.mjs`: open a call, say a line, wait for the agent to finish, read the transcript and agent states.
- `lib/stack.mjs`: the audit log, memory rows, logs and listeners, read from outside the services.
