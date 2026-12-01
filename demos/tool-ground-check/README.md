# Tool ground check

> Status: authored, not recorded. The spec and narration are written against the current console. No live take and no fixture dry run has run. Times are filled in after the first accepted take.

The admin asks the ground check to read a proposed tool against policy text. The first rule denies the tool, so the check fails and says why. A rule about another tool passes, and the page says a pass is not an approval. One seat, about 1 minute, 6 narrated lines.

## What it shows

| Chapter | Seat | On screen | Function ids |
|---|---|---|---|
| 1 Fail, then pass | Admin | The Ground check panel; a tool name and the rule `deny tool <name>`; the result "Failed" with "the policy denies this tool"; a rule about another tool; "Passed" with "Nothing was activated. A pass is not an approval."; the "Actions in this session" list with both checks | F4, FE9 |

The spec asserts each claim before its line: the failed pill and its reason, the passed pill and the no-effect sentence, both rows in the session list, and that the tool list (names and states) is the same before and after.

## What it does not show

- Moving a tool through approve, canary and active. See canary-then-live-tool.
- The ground check for an agent, or with a connector. The panel has both. This take uses a tool with no connector.
- Policy text from the Policies page. The rule is typed in the panel.

## Seats and logins

| Seat | Login | Window |
|---|---|---|
| Admin | `demo-admin-1` from `secrets/demo-roster.md` | Console `/tools` |

## Prerequisites

- The live demo stack with the console.
- Clips made: `scripts/demo_narration.sh tool-ground-check`.

## State it changes, and clean up

| Change | Lasts | Clean up |
|---|---|---|
| Two audit rows, `tools.ground_check` | For good (the audit log only grows) | None |

No tool, flow or policy is written. The spec checks the tool list is unchanged.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/tool-ground-check
scripts/demo_narration.sh tool-ground-check
cd e2e && DEMO_CONFIRM=1 perl -e 'alarm 300; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/tool-ground-check.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D $D/admin.webm demos/tool-ground-check/tool-ground-check-demo.mp4
python3 scripts/check_demo_assets.py
```

From a worktree, set `DEMO_ROSTER` to the main checkout's roster file. Dry run offline: fixture console (`npm run dev:shots` in `synapse/console/web`), then `DEMO_FIXTURES=1 DEMO_CONSOLE=http://127.0.0.1:5174`.

## Demo data

Synapse Bank is fictional. A "Demo data" tag stays on screen. The tool name `demo_branch_lookup` does not exist in the tool list.

## Chapters

| Time | Chapter |
|---|---|
| tbd | Fail, then pass |

## Takes

| Run | Result |
|---|---|
| - | Not recorded yet |

## Before recording

- UNVERIFIED: every selector. They come from `ToolsScreen.tsx` and the old numbered spec (`git show 85d2e387:e2e/demo/19-ground-check.spec.mjs`).
- The ground check reads the policy text only. It does not read the stored policy, so the take cannot change a real policy.
