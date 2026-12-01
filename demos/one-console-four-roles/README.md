# One console, four roles

> Status: not recorded (PL01). The spec and `narration.json` are authored against the current product (2026-11-30); nothing has run against the live stack.

One console serves four kinds of staff. Each role sees only its own pages, and any other page says "Not available" and names the role it needs. This video signs in as an agent, a supervisor, a flow designer and an admin, then as one person who is both admin and supervisor. About 1:15, 13 lines (172 words), 5 seats.

## Seats

| Seat | Login | On camera |
|---|---|---|
| agent | `demo-agent-1` | Nav: Desk, My calls, Approvals. `/flows` says Not available |
| supervisor | `demo-sup-1` | Floor home, team, queue, alerts, quality. `/tools` says Not available |
| designer | a fresh made-up flow designer | Workflows home, flows, lines, tools, simulator. `/users` says Not available |
| admin | `demo-admin-1` | Overview home, flows, lines, policies, tools, users. `/wall` says Not available |
| stacked | `demo-admin-sup` | Both sets of pages: roles stack (ADR 0157) |

## Chapters

| Time | Chapter | Proof on screen | Function ids |
|---|---|---|---|
| tbd | Open | Title card |  |
| tbd | One seat per role | Nav links match `nav-by-roles.json`; a page outside the role shows the Not available status | F10 |

The spec asserts every narrated claim: the nav links of each role (from `synapse/console/web/src/api/nav-by-roles.json`), that the gated path is not in the nav, and the "Not available" status when the gated URL is opened.

## What it does not show

- The superuser (the owner only).
- Server refusals on the API: the gate shown is the console page.
- A seeded flow-designer login: the roster has none, so `demo-admin-1` makes one for the take (ADR 0157). Seeding `demo-flow-1` in `stack.sh seed` would drop that step.

## Owner steps before each take

1. Stack up with the demo roster (`STACK_DEMO=1`).
2. Clips made (see Reproduce).

## What a take changes

Five sign-ins (each is an audit row). One made-up flow designer `one-console-xxxxxx`, created by `demo-admin-1`, activated off camera and disabled by the spec at the end. Users are never deleted, so the row stays.

## Takes

| Run | Result |
|---|---|
| not recorded yet | |

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/one-console-four-roles
scripts/demo_narration.sh one-console-four-roles
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md perl -e 'alarm 420; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/one-console-four-roles.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/one-console-four-roles-demo.mp4 --seat agent=$D/agent.webm --seat supervisor=$D/supervisor.webm --seat admin=$D/admin.webm --seat stacked=$D/stacked.webm
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` to the main checkout's roster. Narration clips need the live tts service, so `scripts/demo_narration.sh` runs only with the stack up.

Dry run offline against the fixture console, no live stack:

```sh
cd synapse/console/web && npm run dev:shots
cd e2e && DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test -c demo/playwright.config.mjs demo/one-console-four-roles.spec.mjs
```

## Before recording: UNVERIFIED

- Checked: `node --check` and eslint (recommended rules) on the spec, the narration ids against the spec, `check_demo_assets.py`, and a fixture dry run (cards, pacing, no command run).
- Not generated: the narration clips (`scripts/demo_narration.sh` needs the live tts service). The first take also checks the line lengths against the real clips.
- Never run live: the spec itself. Selectors and texts come from the console source (`synapse/console/web/src`), not from a run. The "Not available" status and nav hrefs are the least certain.
