# Switch call routing

> Status: not recorded. The spec and `narration.json` are written; nothing has run against the live stack, and no clips are made.

A supervisor changes how the system picks a person for a call handed to staff. The change happens only after a confirm. The demo cancels once, confirms, then switches back. About 1 minute, 18 lines, one seat. Plan id SP03, authored against the current product (Settings is in the supervisor's nav; the panel is `RoutingPanel.tsx`).

## Seats

| Seat | Login | On camera |
|---|---|---|
| supervisor | `demo-sup-1` | Settings, panel "Call routing" |

## Chapters

| Chapter | Proof on screen | Function ids |
|---|---|---|
| Open | Title card | |
| 1 Settings, first switch | Nav "Settings", the panel lead, "Round robin (Current)", pick Rules, dialog "Change routing mode?" with "Routing changes from Round robin to Rules. It applies to the next call handed to staff.", Cancel (still Current), pick and confirm "Switch to Rules", "Last changed by ... on ..." | SV13 |
| 2 Back | Pick Round robin, confirm "Switch to Round robin", Round robin (Current) | SV13 |

The spec asserts each of these, and that Change routing mode is enabled only after a different mode is picked.

## What it does not show

- The Scored mode, or what Rules does to a real offer. Only the setting and its confirm.
- The audit rows ("routing mode changed"). Both PUTs are audited, but no spec step reads them.
- A stale-version conflict (409) or another person changing it.

## Owner steps before each take

1. The routing mode is Round robin ("Not changed yet", or a past change back to it). The spec refuses otherwise.
2. No call is live. The spec refuses otherwise: the change applies to the next call handed to staff, so keep this take serial with the call demos.
3. Clips made: `scripts/demo_narration.sh switch-call-routing`.

## What a take changes

The routing mode is written twice (`PUT /api/routing/mode`, audited) and ends where it started. A failed take puts the starting mode back through the API in its `finally`.

## Takes

| Run | Result |
|---|---|
| not recorded yet | |

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/switch-call-routing
scripts/demo_narration.sh switch-call-routing
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md \
  perl -e 'alarm 300; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/switch-call-routing.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/supervisor.webm demos/switch-call-routing/switch-call-routing-demo.mp4
python3 scripts/check_demo_assets.py
```

Dry run offline: `cd synapse/console/web && npm run dev:shots`, then `DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174` with the same spec.

## Before recording: UNVERIFIED

- The whole spec against the live console and against the fixture console (no `node_modules` in the authoring worktree).
- The panel and dialog locators: `.panel` filtered by the "Call routing" heading, radios by name prefix, the dialog as `dialog` or `alertdialog`.
- Whether a take at 1280x720 shows the whole panel without scrolling.
