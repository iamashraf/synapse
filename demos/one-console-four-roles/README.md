# One console, four roles

> Status: not recorded (PL01). The spec and `narration.json` are authored against the current product (2026-11-30); nothing has run against the live stack.

One console serves several roles. Each role sees only its own pages, and any other page says "Not available" and names the role it needs. This video signs in as an agent, a supervisor, an admin, and one person who is both admin and supervisor. About 1:15, 11 lines (141 words), 4 seats.

## Seats

| Seat | Login | On camera |
|---|---|---|
| agent | `demo-agent-1` | Nav: Desk, My calls, Approvals. `/flows` says Not available |
| supervisor | `demo-sup-1` | Floor home, team, queue, alerts, quality. `/tools` says Not available |
| admin | `demo-admin-1` | Overview home, flows, lines, policies, tools, users. `/wall` says Not available |
| stacked | `demo-admin-sup` | Both sets of pages: roles stack (ADR 0157) |

## Chapters

| Time | Chapter | Proof on screen | Function ids |
|---|---|---|---|
| tbd | Open | Title card |  |
| tbd | One seat per role | Nav links match `nav-by-roles.json`; a page outside the role shows the Not available status | F10 |

The spec asserts every narrated claim: the nav links of each role (from `synapse/console/web/src/api/nav-by-roles.json`), that the gated path is not in the nav, and the "Not available" status when the gated URL is opened.

## What it does not show

- A flow designer. The demo roster has no flow-designer login, so the fourth seat is a stacked persona instead. BLOCKED-PRODUCT, smallest build: seed `demo-flow-1` (role flow_designer) in `stack.sh seed` and the roster.
- The superuser (the owner only).
- Server refusals on the API: the gate shown is the console page.

## Owner steps before each take

1. Stack up with the demo roster (`STACK_DEMO=1`).
2. Nothing else: read only, four sign-ins.
3. Clips made (see Reproduce).

## What a take changes

Four sign-ins (each is an audit row). No data changes.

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

- The whole spec: it passes `node --check`, tsc and eslint, but has not run live.
- Selectors and texts come from the console source (`synapse/console/web/src`), not from a run.

