# Stack health and recreate

> Status: not recorded (PL14). The spec and `narration.json` are authored against the current product (2026-11-30); nothing has run against the live stack.

`stack.sh status` shows every service and its health, the console API answers its own check, `precheck` runs the recreate refusals and changes nothing, and `recreate` rebuilds one service alone (default: knowledge) and it returns healthy. About 1:30, 10 lines (100 words), one seat.

## Seats

| Seat | Login | On camera |
|---|---|---|
| operator | a terminal drawn as a plain page | Four command screens |

## Chapters

| Time | Chapter | Proof on screen | Function ids |
|---|---|---|---|
| tbd | Open | Title card |  |
| tbd | Health | `stack.sh status | head -14`, `curl /api/health` | H2 |
| tbd | Precheck | `stack.sh precheck knowledge`: "precheck ok" | H2 |
| tbd | Recreate | `stack.sh recreate knowledge`, then its status row `running healthy` | H2 |

The spec asserts every narrated claim: `running healthy` and no `unhealthy`, `"ok": true`, "precheck ok: recreate knowledge would not be refused", and the service healthy again after the recreate. Each command runs off camera first; the screens show what it printed (`e2e/demo/terminal.mjs`).

## What it does not show

- `up`, `down`, `reset` and image rebuilds.
- `livekit` and `langfuse-web`: recreate refuses them (their TLS sidecars share the network namespace).

## Owner steps before each take

1. The live stack up with the overlay `STACK_DEMO=1 STACK_MTLS=1 STUDIO_USE_ANT_LOGIN=1`.
2. Owner OK to restart one app service for a few seconds (standing OK for app services). Nobody else mid-call on that service.
3. Clips made (see Reproduce).

## What a take changes

One service recreated with `up -d --no-deps --force-recreate`; its volumes stay. `DEMO_RECREATE_SERVICE` picks another (never livekit or langfuse-web).

## Takes

| Run | Result |
|---|---|
| not recorded yet | |

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/stack-health-and-recreate
scripts/demo_narration.sh stack-health-and-recreate
cd e2e && DEMO_CONFIRM=1 DEMO_RECREATE_CONFIRM=1 DEMO_REPO=$HOME/github_space/synapse perl -e 'alarm 900; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/stack-health-and-recreate.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/operator.webm $D/stack-health-and-recreate-demo.mp4
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` to the main checkout's roster and `DEMO_REPO` to the main checkout (the commands need its `.venv`, `.pki` and `.secrets`). Narration clips need the live tts service, so `scripts/demo_narration.sh` runs only with the stack up.

Dry run offline against the fixture console, no live stack (every screen says "(dry run: not run)"):

```sh
cd synapse/console/web && npm run dev:shots
cd e2e && DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test -c demo/playwright.config.mjs demo/stack-health-and-recreate.spec.mjs
```

## Before recording: UNVERIFIED

- The whole spec: it passes `node --check`, tsc and eslint, but has not run live.
- Selectors and texts come from the console source (`synapse/console/web/src`), not from a run.
- The commands in the spec were run by hand for this authoring except where the README says otherwise.
