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
