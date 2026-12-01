# answer-settings: how many passages an answer reads, and how freely it is written

> Status: not recorded. Authored 2026-11-30 and never run: no live take, no fixture dry run. The spec and the narration are written against the current product. Times are filled in after the first accepted take.

An admin changes two settings for the General help specialist, passages per answer and temperature. A saved change applies to the next question with no restart. Bad values are refused with a reason, citations are locked on for Products and loans, and the originals are put back. One seat: the admin, on `/policies`. About 1.75 minutes, 19 narrated lines (184 words).

## Current product

Written against the current product (`/policies`, ADR 0029). The refusals shown are the console's own checks before it sends anything (`features/policies/problem.ts`); the server enforces the same bounds. The spec also runs on the fixture console, so it can be dry-run without the stack.

## What it shows

| Chapter | On screen | Function ids |
|---|---|---|
| 1 The settings | One panel per specialist; Passages per answer (1 to 6), Temperature (0 to 1); Products and loans: "Always required here" | KN9, KN10 |
| 2 Change and save | Passages and temperature changed on General help; "General help settings saved." | KN9 |
| 3 Bad values | Nine passages: "must be a whole number from 1 to 6"; top-p with temperature: "Set temperature or top-p, not both." | KN9 |
| 4 Restore | The originals typed back and saved; after a reload the panel shows them; the stack reports them again | KN9 |

The spec asserts each save toast, both refusal texts, the reloaded values, and, live, that the stack's General help settings equal what they were before. `finally` restores them through the API when a take stops half way.

## What it does not show

- The answers these settings shape.
- Switching citations off for General help (a live behaviour change the demo does not make).
- The index type switch, which is not a setting here.

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| General help top-k and temperature, then restored (two saves, both in the audit log) | Minutes | Restored by the spec; `finally` restores through the API |
| Nothing else | - | - |

## Seats and logins

| Seat | Login (from `secrets/demo-roster.md`) | Window |
|---|---|---|
| Admin | The admin login | Console `/policies` |

## Prerequisites

- The live demo stack with retrieval settings configured (the console `/policies` page lists two panels). Offline: the fixture console (`cd synapse/console/web && npm run dev:shots`).
- The admin login in `secrets/demo-roster.md`.
- No take that asks a knowledge question runs at the same time: a saved change applies to the next question (the coverage plan: serial with answer takes).
- Narration clips: `scripts/demo_narration.sh answer-settings`.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/answer-settings
scripts/demo_narration.sh answer-settings
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md npx playwright test -c demo/playwright.config.mjs --headed demo/answer-settings.spec.mjs
cd .. && node scripts/demo_narrated_mux.mjs $D demos/answer-settings/answer-settings-demo.mp4 --seat admin=$D/admin.webm
python3 scripts/check_demo_assets.py
# dry run offline, from e2e/: DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test -c demo/playwright.config.mjs demo/answer-settings.spec.mjs
```

## Demo data

Synapse Bank is fictional. A "Demo data" tag stays on screen. The spec reads the original values from the stack at run time and nothing is hard-coded.
