# Memory retention sweep

> Status: not recorded. The spec and narration are written; no live take or dry run has run. The commands were checked by hand: the five tests pass and the live counts read. Times are filled in after the first accepted take.

Memory facts expire 90 days after their last write, and one customer keeps at most 50. Each sweep that deletes facts writes one audit row with a count. The demo shows the two limits from the code, five tests that move a fake clock, and the live store's counts and audit rows. One seat (operator), about 1 minute, 11 narrated lines.

## What it shows

| Screen | Command | What the screen proves |
|---|---|---|
| 1 | `python -c "from synapse.memory.app import FACT_TTL, FACTS_PER_CUSTOMER ..."` | The two limits, read from the code: 90 days, 50 facts |
| 2 | `pytest -v` on five named tests | Expiry at day 89 and 91 with the `memory.retention` audit row, an expired fact not served before the sweep, the tombstone kept, the oldest fact dropped at the cap, a weaker tier unable to push out a stronger one |
| 3 | `sqlite3 -readonly memory.db` | Live fact count, customer count, and the most facts one customer holds (at most 50) |
| 4 | `grep memory.retention audit.jsonl` | The live audit rows (action and count), and a count of them |

The spec refuses to record if a test fails, if the live store holds a customer over 50 facts, or if the audit screen shows anything but rows and a count.

## What it does not show

- A real 90-day wait. The tests move the clock.
- A sweep on this stack. The live demo stack is younger than 90 days, so `retention rows` reads 0 and the screen says so.
- The cap at 50. The cap test sets it to 3 so it runs fast; screen 1 shows the real constant and screen 3 the live maximum.
- Fact text, ids or customer ids. The live screens show counts only.
- The erasure routes (see prove-the-record).

## Seats and logins

One seat, the operator, in a terminal drawn as a plain page. No console login.

## Prerequisites

- `DEMO_REPO` names the main checkout: it holds `.venv`, `results/stack/memory/memory.db` and `audit.jsonl`.
- `sqlite3` on the host (macOS has it).
- Clips made: `scripts/demo_narration.sh memory-retention-sweep`.

## State it changes, and clean up

None. The tests use a temp store. The live files are opened read only.

## Owner steps

None.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out DEMO_REPO=$HOME/github_space/synapse
scripts/demo_narration.sh memory-retention-sweep
cd e2e && DEMO_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/memory-retention-sweep.spec.mjs
cd .. && node scripts/demo_narrated_mux.mjs $DEMO_OUT/memory-retention-sweep $DEMO_OUT/memory-retention-sweep/operator.webm demos/memory-retention-sweep/memory-retention-sweep-demo.mp4
python3 scripts/check_demo_assets.py
```

Dry run: `DEMO_FIXTURES=1` (no command runs).

## Demo data

Synapse Bank and its customers are fictional. The live screens show counts and audit rows (an action name and a count). They never show fact text or any id.

## Chapters

| Time | Chapter |
|---|---|
| tbd | The two limits |
| tbd | The tests |
| tbd | The live store and its audit rows |

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet |

## Before recording

- UNVERIFIED: the pytest -v lines and the python screen fit the 400 px and 330 px screens.
- UNVERIFIED: the memory volume is still a host folder at `results/stack/memory` (the compose file and runbook say so).
