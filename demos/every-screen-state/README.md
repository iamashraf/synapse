# Every screen state

> Status: not recorded. The spec ran once as a fixture dry run (it passes, 1.7 min on fallback timings). Clips are not made and no take exists. Times are filled in after the first accepted take.

The console's Panel states page shows one panel in every state: loading, empty, error, disconnected, permission denied, live data by role, hidden or disabled, masked reveal and feedback. Every real screen uses these same panels. One seat (the fixture console), about 1.5 minutes, 15 narrated lines.

## What it shows

| Chapter | On screen | What it proves |
|---|---|---|
| States | Panels Loading, Empty, Error, Disconnected, Permission denied | Skeleton; "No calls in the last hour" and Check again; "Could not load recent calls." with a reference; "Live updates paused."; "Not available" |
| Role | Live data as supervisor, then as agent | The table (supervisor), then "Not available. Your role is agent" |
| Actions | Hidden or disabled, then back as supervisor | "Take over is not shown" for an agent; Order replacement disabled with its reason; Take over appears for a supervisor |
| Value and feedback | Masked value, Reveal, Show a toast | The card number stays masked until Reveal, then "Written to the audit log"; the toast "Published." |

The spec asserts the text of every panel before its line, that the page holds 9 panels, and that the made-up card number is absent until Reveal.

## What it does not show

- The dangerous-action confirm dialog (typed name). The narration says so.
- Real data. Every panel reads the in-memory fixture API.
- Any live screen. `/states` exists only in the fixture build (`VITE_FIXTURES=1`, `app/routes.ts`), so this demo cannot run on the live console.

## Seats and logins

One seat, the fixture console. There is no login. The spec switches the "Fixture user" between supervisor and agent.

## Prerequisites

- The fixture console: `cd synapse/console/web && npm run dev:shots` (port 5174, pinned fixture time).
- Clips made: `scripts/demo_narration.sh every-screen-state` (needs the tts service; the take itself needs no stack).

## State it changes, and clean up

None. The fixture API is in memory and resets on reload.

## Owner steps

None. This is a fixture build demo, so it can be recorded any time and shares nothing with the live stack.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/every-screen-state
(cd synapse/console/web && npm run dev:shots) &
scripts/demo_narration.sh every-screen-state
cd e2e && DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test -c demo/playwright.config.mjs --headed demo/every-screen-state.spec.mjs
cd .. && node scripts/demo_narrated_mux.mjs $D $D/operator.webm demos/every-screen-state/every-screen-state-demo.mp4
python3 scripts/check_demo_assets.py
```

## Demo data

All data is fixture data and fictional. A "Demo data" tag stays on screen. The card number shown on Reveal is made up.

## Chapters

| Time | Chapter |
|---|---|
| tbd | The states |
| tbd | The same panel by role |
| tbd | Hidden or disabled |
| tbd | Masked value and feedback |

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet. One fixture dry run passed |

## Before recording

- The caption moves to the top when it would cover a lit panel, and can overlap the header's Fixture user switcher for a moment. Check the first take.
- With clips the take runs longer than the dry run's fallback timing.
