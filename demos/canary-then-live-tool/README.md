# Canary, then a live tool

> Status: authored, not recorded. The spec and narration are written against the current console. No live take and no fixture dry run has run. Times are filled in after the first accepted take.

A connector tool goes live in stages. The admin approves it, starts its canary and puts one call on the allow-list. That caller's lookup works, and an unlisted caller is not offered the tool. After Activate, the same unlisted caller's lookup works. The proof is the tool's own audit trail. One narrated seat, about 2.5 minutes, 13 narrated lines.

## What it shows

| Chapter | Seat | On screen | Function ids |
|---|---|---|---|
| 1 Stages | Admin with supervisor rights | The Tools page; the tool's row as Draft; Approve; Start canary; the Canary allow-list with one call id and share 0 | FE12, FE17, F6 |
| 2 Canary | Admin; two callers in their own windows (not on screen) | The tool's audit trail: `tools.call` success `tool_ok` for the listed call; no `tools.call` row for the unlisted call (the tool is never offered to it) | FE12, FE17 |
| 3 Active | Admin | Activate; the same unlisted caller's call succeeds; the row is Active | FE12, FE17 |

The spec asserts every claim before its line: each state change (the success toast and the pill), the saved allow-list, and the audit rows by API and on screen. It finds each caller's call id itself, from the live calls, so nothing is hard-coded.

## What it does not show

- The owner registering the connector. See connector-hosts.
- The callers' windows. They are not on screen, so the replies are not shown. The audit rows are the evidence.
- A tool's content. The connector returns fixed demo JSON for a branch code.
- Moving a tool back or deleting it. The console has neither.

## Seats and logins

| Seat | Login | Window |
|---|---|---|
| Admin with supervisor rights | `demo-admin-sup` from `secrets/demo-roster.md` | Console `/tools` |
| Caller A, caller B | None. Anonymous chats on the customer page, each in its own window. No customer is used or verified | Customer page |

## Prerequisites

- The live demo stack with the console, call-state, the worker and the demo customer page.
- The owner has installed the demo connector: `deploy/demo-connectors.json` copied to `results/stack/connectors/connectors.json`, with `demo-crm` and the egress proxy up (`deploy/compose.demo.yaml`). Without it, creating the tool is refused and the spec stops at once.
- No call is live. The spec refuses otherwise, because it must find its own two chats.
- `DEMO_FLOWS_DIR` set to the absolute path of the live stack's `flows/` (the main checkout). The spec backs it up to `$DEMO_OUT/canary-then-live-tool/flow-seed/flows-backup` before its first flow write.
- A connector tool is offered and allowed only on a flow step that lists it. The spec seeds this itself: after making the tool, it publishes a new version of the `main` line's flow whose start step lists the tool and binds the line to it.
- Model credit for about 4 turns (two greetings, three asks). Book it in the demo spend ledger.
- Clips made: `scripts/demo_narration.sh canary-then-live-tool`.

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| The tool `bd_lookup_<letter>` on `demo_crm`, ending Active | For good (no move back, no delete). No later call is offered it once the line is bound back, because no bound step lists it | None. Record this demo last in a cycle. A retake makes the next free letter, a to z |
| A new version of the `main` line's flow whose start step lists the tool, published (the version before it is retired) | For good (append-only) | None. The spec's flow writes are in `flow-seed/writes.json` |
| The `main` line bound to that version | Until the spec ends | The spec binds the line back to its old version in its clean-up |
| Two chats, with call records and model calls | For good | None |
| Audit rows for each step and each call | For good | None |

## Owner steps

Before the take: install the connector file (above), start the egress proxy and `demo-crm`, and book the credit. After the take: nothing. The active tool stays.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/canary-then-live-tool
scripts/demo_narration.sh canary-then-live-tool
cd e2e && DEMO_CONFIRM=1 DEMO_FLOWS_DIR=/abs/path/to/live/flows perl -e 'alarm 900; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/canary-then-live-tool.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/admin.webm demos/canary-then-live-tool/canary-then-live-tool-demo.mp4
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` to the main checkout's roster file. No fixture dry run: the spec needs the connector and two real chats, so it skips itself on the fixture console.

## Demo data

Synapse Bank is fictional. A "Demo data" tag stays on screen. The callers are anonymous and type a made-up branch code (ABC). The connector's host name is not shown on the Tools page rows used here.

## Chapters

| Time | Chapter |
|---|---|
| tbd | Stages |
| tbd | Canary |
| tbd | Active |

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet |

## Before recording

- UNVERIFIED: every selector. They come from `ToolsScreen.tsx`, `ToolDetail.tsx` and `tools/messages.ts`. No old spec drove the lifecycle buttons.
- UNVERIFIED: that the model calls the tool when asked by name, and that the per-tool audit trail lists the worker's `tools.call` rows. The spec waits up to 3 minutes for each row and then fails.
- UNVERIFIED: that the details panel refetches the trail when it is opened again. The spec closes and opens it up to 6 times.
- UNVERIFIED: that the stack's tools export refreshes within seconds of Activate (`tools_export.py`, `EXPORT_MAX_AGE`). A stale export would hide the tool and fail the last row.
- UNVERIFIED: the flow seed (draft, publish, bind and the bind back) through the console API. It needs `flows.publish` and `lines.bind` for `demo-admin-sup`.
- RE-RECORD: any earlier take predates the flow-step gate. Without the seeded step, neither caller is offered the tool.
- Long still stretches are expected while the callers' replies arrive (up to about 30 s). Check them in review (`check_demo_gaps.mjs`).
- Related, not changed: `prove-the-record` uses a tool `branch_lookup` on the same connector. This demo uses its own tool names.
