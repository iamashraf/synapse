# My calls

> Status: not recorded. The spec and `narration.json` are ready; nothing has run against the live stack.

An agent opens My calls and sees only the calls and chats they handled, newest first. Each row says how it ended. A call shows only the last four characters of its ID, and the page has nothing to click. About 45 seconds, 10 lines, one seat. No call or status changes.

## Seats

| Seat | Login | On camera |
|---|---|---|
| agent | `demo-agent-1` | The desk, then My calls |

## Chapters

| Time | Chapter | Proof on screen | Function ids |
|---|---|---|---|
| tbd | Open | Title card | |
| tbd | My calls | Nav "My calls", heading "My calls", "Calls and chats you handled, newest first. Only your own. Read only.", table "Calls you handled", column "How it ended", a Call cell "…" plus 4 characters, column "Summary" | DK7 |
| tbd | Close | End card | |

The spec asserts every narrated claim: the URL `/desk/calls`, the intro sentence, at least one row, the call cell matching `…` plus 4 hex characters, no link and no button in the table, and a row click that leaves the URL unchanged. Source: `features/desk/MyCallsScreen.tsx`, `myCallsMessages.ts`; `ui/Table.tsx` gives the table its `aria-label`, and with no `sorting` and no `onActivate` (My calls passes neither) it renders no header button and no row handler.

## What it does not show

- Another agent's calls, or a proof that they are missing. The server returns the signed-in person's own rows only (`callstate/staff_escalation.py`), and the video has one login.
- A transcript or recording: My calls links to neither.
- How many calls the agent has: the narration names no count.

## Owner steps before each take

1. `demo-agent-1` has handled at least one call or chat, for example after `a-person-takes-over` or `sensitive-topic-to-a-person` (the plan's batch B2 runs CX13 before CX17). `decline-an-offer` adds none: nobody accepts there. The spec refuses with no rows.
2. `demo-agent-1` is Offline, so no offer can arrive on camera. The spec refuses otherwise and changes nothing.
3. Clips made (see Reproduce).

## What a take changes

No call and no status. One GET of `/api/agent/calls`; the open Desk page sends its presence heartbeats (every 15 s) while it is up.

## Takes

| Run | Result |
|---|---|
| not recorded yet | |

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/my-calls
scripts/demo_narration.sh my-calls
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md \
  perl -e 'alarm 300; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/my-calls.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/agent.webm demos/my-calls/my-calls-demo.mp4
python3 scripts/check_demo_assets.py
```

Dry run offline against the fixture console (its 8 sample rows), no live stack:

```sh
cd synapse/console/web && npm run dev:shots
cd e2e && DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174 npx playwright test -c demo/playwright.config.mjs demo/my-calls.spec.mjs
```

## Before recording: UNVERIFIED

- The whole page live: "Built, not verified live" (`demos/demo.md`). No take or fixture run has opened it from a spec yet.
- The fixture dry run: not run (no `node_modules` in the authoring worktree).
- The Call cell found by its `aria-label` "Call ending xxxx" through `getByLabel`.
- demo-agent-1's current rows on the live stack.
