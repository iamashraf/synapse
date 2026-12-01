# Specialist roster

> Status: authored, not recorded. The spec and narration are written against the current console. No live take and no fixture dry run has run. Times are filled in after the first accepted take.

The admin opens the Specialist agents page and reads who the AI specialists are, which prompt version each runs and which tools each may call. A tag marks the tools that change customer data. One seat, about 45 seconds, 7 narrated lines.

## What it shows

| Chapter | Seat | On screen | Function ids |
|---|---|---|---|
| 1 The roster | Admin | Page title; "Read only."; the first specialist's card; "Prompt version"; its tool list; the "Changes data" tag | F3, FE8 |

The spec asserts each claim before its line: the heading, the read-only text, one card per specialist, the "Prompt version" label, a card with a tool list, and at least one "Changes data" tag.

## What it does not show

- Editing a specialist, its prompt or its tools. The page has no edit control.
- Where a specialist's tools are granted. That is a flow step (see build-and-publish-a-flow and flow-steps).
- A tool's lifecycle state. See canary-then-live-tool.

## Seats and logins

| Seat | Login | Window |
|---|---|---|
| Admin | `demo-admin-1` from `secrets/demo-roster.md` | Console `/agents` |

A flow designer sees the same page (`nav-by-roles.json`). The roster has no flow designer login, so the take uses the admin.

## Prerequisites

- The live demo stack with the console.
- Clips made: `scripts/demo_narration.sh specialist-roster` (needs the stack's tts service).

## State it changes, and clean up

None. The page reads the catalogue.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/specialist-roster
scripts/demo_narration.sh specialist-roster
cd e2e && DEMO_CONFIRM=1 perl -e 'alarm 300; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/specialist-roster.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/admin.webm demos/specialist-roster/specialist-roster-demo.mp4
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` to the main checkout's roster file. Dry run offline: start the fixture console (`cd synapse/console/web && npm run dev:shots`), then run the spec from `e2e/` with `DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174`.

## Demo data

Synapse Bank is fictional. A "Demo data" tag stays on screen. The page shows agent and tool names only.

## Chapters

| Time | Chapter |
|---|---|
| tbd | The roster |

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet |

## Before recording

- UNVERIFIED: every selector. They come from `AgentsScreen.tsx` and the old numbered spec (`git show 85d2e387:e2e/demo/23-agents.spec.mjs`).
- UNVERIFIED: that some live specialist has a tool tagged "Changes data". The spec fails clearly if none does.
