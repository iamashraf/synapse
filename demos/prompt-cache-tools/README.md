# Prompt cache tools

> Status: not recorded. The spec and narration are written; no live take or dry run has run. Times are filled in after the first accepted take.

Two scripts show whether each Claude call site's repeated prefix is long enough to cache, and what a cache would save. The first counts tokens with the free count endpoint. The second replays a simulated cache and makes no API call. One seat (operator), about 45 seconds, 11 narrated lines.

## What it shows

| Screen | Command | What the screen proves |
|---|---|---|
| 1 | `scripts/cache_count_tokens.py` | One row per call site: model, exact prefix token count, `over` or `UNDER` the 512 token floor |
| 2 | `scripts/cache_replay.py --simulate` | A header that says SIMULATED, then calls, input, cache creation, cache read and hit ratio per site, and an ALL row |

The spec asserts at least 8 rows in the form `<site> <model> <n> over|UNDER` and a `source: SIMULATED` line with an `ALL` row.

## What it does not show

- Live cache hits from real calls. `cache_replay.py --usage` and `--from-ledger` read recorded usage, and the stack has none to show yet.
- A number the narration states. Counts and ratios change with every prompt edit, so the narration names none.
- Any call to `messages.create`. The count script never makes one.

## Seats and logins

One seat, the operator, in a terminal drawn as a plain page. The count script uses the host `ant` login (`make_sdk`), and no key is read or printed.

## Prerequisites

- `ant auth status` shows an active credential for the workspace.
- `DEMO_REPO` names a checkout with `.venv` (the main checkout, or a worktree with `.venv` linked in).
- Clips made: `scripts/demo_narration.sh prompt-cache-tools`.

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| About 15 count_tokens requests (free endpoint, no tokens billed) | None | None. Book the run in the spend ledger as 0 |

Nothing is written to disk. `--out` is not used.

## Owner steps

Confirm the credit gate: `DEMO_CREDIT_CONFIRM=1` says the owner accepts the count requests. Run the credit demos one at a time (plan, group B7).

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out DEMO_REPO=$HOME/github_space/synapse
scripts/demo_narration.sh prompt-cache-tools
cd e2e && DEMO_CONFIRM=1 DEMO_CREDIT_CONFIRM=1 npx playwright test -c demo/playwright.config.mjs --headed demo/prompt-cache-tools.spec.mjs
cd .. && node scripts/demo_narrated_mux.mjs $DEMO_OUT/prompt-cache-tools $DEMO_OUT/prompt-cache-tools/operator.webm demos/prompt-cache-tools/prompt-cache-tools-demo.mp4
python3 scripts/check_demo_assets.py
```

Dry run: `DEMO_FIXTURES=1` (no command runs).

## Demo data

Synapse Bank and its customers are fictional. The count request carries repo prompt text, tool schemas and one user message "x". No caller data leaves the machine.

## Chapters

| Time | Chapter |
|---|---|
| tbd | Count the prefix |
| tbd | Replay a simulated cache |

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet |

## Before recording

- UNVERIFIED: all call sites resolve a model and answer count_tokens (the script has not run in this work).
- UNVERIFIED: the full row list fits the 400 px screen.
