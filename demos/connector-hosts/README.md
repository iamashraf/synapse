# Connector hosts

> Status: authored, not recorded. The spec and narration are written against the current console. No live take and no fixture dry run has run. Times are filled in after the first accepted take.

A tool can reach only the hosts the owner registered. The admin asks to add a host in the console and is refused. The registry does not change, and the refusal is a row in the Audit log. One seat, about 1 minute, 6 narrated lines.

## What it shows

| Chapter | Seat | On screen | Function ids |
|---|---|---|---|
| 1 The refused add | Admin | The Connector registry (host column blurred); "Connectors are registered by the owner from the shell."; the Add a host dialog; "Not added. Only the owner can register hosts." with `egress_owner_only`; the same row count; the Audit log filtered to `connectors.add` with a refused row | F5, FE10 |

The spec asserts each claim before its line: the owner note, the dialog's own warning, the refusal text and code, an unchanged row count, the session list's "Adding a host was refused", and a refused audit row for the request.

## What it does not show

- The owner registering a host. That is a shell step on the machine, outside the console.
- A tool using a registered connector. See canary-then-live-tool.
- Host names. The Host column is blurred.

## Seats and logins

| Seat | Login | Window |
|---|---|---|
| Admin | `demo-admin-1` from `secrets/demo-roster.md` | Console `/tools`, then `/audit` |

The owner is not a console seat. The persona model has no owner login: registering a host is the shell.

## Prerequisites

- The live demo stack with the console. At least one registered connector, so the registry table shows (otherwise the table is replaced by a note and the spec fails on its first check). The owner copies `deploy/demo-connectors.json` to `results/stack/connectors/connectors.json`.
- Clips made: `scripts/demo_narration.sh connector-hosts`.

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| One audit row, `connectors.add`, refused | For good | None |

Nothing is added to the registry.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/connector-hosts
scripts/demo_narration.sh connector-hosts
cd e2e && DEMO_CONFIRM=1 perl -e 'alarm 300; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/connector-hosts.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/admin.webm demos/connector-hosts/connector-hosts-demo.mp4
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` to the main checkout's roster file. Dry run offline: fixture console (`npm run dev:shots` in `synapse/console/web`), then `DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174`.

## Demo data

Synapse Bank is fictional. A "Demo data" tag stays on screen. The throwaway request uses the reserved host `example.invalid`. Host names in the registry are blurred.

## Chapters

| Time | Chapter |
|---|---|
| tbd | The refused add |

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet |

## Before recording

- UNVERIFIED: every selector. They come from `ToolsScreen.tsx`, `AuditScreen.tsx` and the old numbered spec (`git show 85d2e387:e2e/demo/21-connectors.spec.mjs`).
- UNVERIFIED: that the admin role may read `/audit` live (the routes table lists `audit.read` for it).
- Check the frames before a commit: the blur must cover every host name.
