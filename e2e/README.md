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

Each run places one call, and each call makes several Claude requests. The second run against the same stack finds the card already frozen and checks that path instead.

## Output

Everything goes under `results/e2e/`:

- `report/`: the HTML report, with the reply delays and the transcript attached.
- `last-call.json`: the last call's turns, agent states and transcript.
- `wav/`: the caller's lines, made once per run.
- `profile/`: the throwaway Chromium profile.

## Helpers

- `lib/caller.mjs`: open a call, say a line, wait for the agent to finish, read the transcript and agent states.
- `lib/stack.mjs`: the audit log, memory rows, logs and listeners, read from outside the services.
