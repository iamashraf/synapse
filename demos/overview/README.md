# The overview

> Status: not recorded (PL04). The spec and `narration.json` are authored against the current product (2026-11-30); nothing has run against the live stack.

The overview is one page with a card for each area: flows, phone numbers, specialist agents, the seven-day model cost, quality and the recent audit rows. Each card opens its page. About 1:00, 9 lines (113 words), one seat.

## Seats

| Seat | Login | On camera |
|---|---|---|
| admin | `demo-admin-sup` (admin and supervisor) | Overview, then the cost page |

## Chapters

| Time | Chapter | Proof on screen | Function ids |
|---|---|---|---|
| tbd | Open | Title card |  |
| tbd | 1 The cards | Intro line, health line, six cards, "Open LLM cost" opens `/cost` | G8 |

The spec asserts every narrated claim: the heading, the intro sentence, the health line, the six card headings, a price or "unpriced" in the cost card, "to review" in the quality card, a "Chain ..." state in the audit card, and the URL after the card link.

## What it does not show

- A plain admin: `demo-admin-1` lacks `cost.read` and `reviews.read`, so those two cards say they need a role. The current product gives cost and quality to supervisors, hence the stacked login.
- Drilling into any page beyond the cost page.

## Owner steps before each take

1. Stack up with the demo roster.
2. Clips made (see Reproduce).

## What a take changes

Nothing: page reads and one navigation.

## Takes

| Run | Result |
|---|---|
| not recorded yet | |

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/overview
scripts/demo_narration.sh overview
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md perl -e 'alarm 300; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/overview.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/admin.webm $D/overview-demo.mp4
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` to the main checkout's roster. Narration clips need the live tts service, so `scripts/demo_narration.sh` runs only with the stack up.

Dry run offline against the fixture console, no live stack:

```sh
cd synapse/console/web && npm run dev:shots
cd e2e && DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test -c demo/playwright.config.mjs demo/overview.spec.mjs
```

## Before recording: UNVERIFIED

- Checked: `node --check` and eslint (recommended rules) on the spec, the narration ids against the spec, `check_demo_assets.py`, and a fixture dry run (cards, pacing, no command run).
- Not generated: the narration clips (`scripts/demo_narration.sh` needs the live tts service). The first take also checks the line lengths against the real clips.
- Never run live: the spec itself. Selectors and texts come from the console source, not from a run. Cards are found as regions named by their h2.
