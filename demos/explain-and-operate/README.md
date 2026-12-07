# Explain and operate

> Status: not recorded, no live dry run. It needs the call from the second demo, which needs B2b.

One call, followed by one id through the console, Langfuse and the audit trail. The id is `call1` of [ai-agent-handles-a-call](../ai-agent-handles-a-call/README.md). This demo only reads.

## One id

| Where | How the id appears | What it shows |
|---|---|---|
| Call page `/wall/<id>` | URL | Path taken, Account actions, Refused attempts, trace id, Open trace, cost by role |
| Explain (same page) | Same call | Per reply: prompt, flow step, checks, worker, knowledge, timings |
| Langfuse session | `/project/synapse/sessions/<id>` | Trace count, tokens, cost |
| Langfuse trace | Open trace link | Agent session, model requests, tool and call-state spans, flow spans |
| Audit log | Resource `call:~<last 6>` | Refused attempts. Other rows carry the id in the API only |
| Audit log, who approved | Not by id: matched by time | `approval.approve` row with the person's name |
| Signed chain (backup) | `call_id` on each row | Decisions of the call, offline verify, tamper detected |
| Quality `/quality/<id>` | URL | Signals, timings, actions, trace link, score card |
| LLM cost `/cost` | Not per call | Cost by role across calls |

## Seats

| Seat | Who | Video |
|---|---|---|
| console | supervisor, call page and Explain | `console.webm` |
| langfuse | Langfuse admin | `langfuse.webm` |
| audit | supervisor, Audit log | `audit.webm` |
| operator | A page that shows real command output | `operator.webm` |
| operate | supervisor, Quality and cost | `operate.webm` |

## Chapters (planned)

| Chapter | Seat | On screen |
|---|---|---|
| 1 The call | console | Path, actions, refusals, trace id |
| 2 Explain each reply | console | Prompt, steps, policy, guard, worker, knowledge, timings, memory, cost, observers, review |
| 3 The same id in Langfuse | langfuse | Session, then spans |
| 4 The audit trail | audit, operator | Filter, Verify chain, who approved the replacement order, offline verify, tamper |
| 5 Operate | operate | Quality review, cost by role |

A section or span with no data is skipped, not narrated. It is listed under `missing` in `blockers.json`.

## What it does not show

- Operator telemetry (Jaeger, metrics). No console screen shows it.
- Tool arguments and results.
- A follow-up case. The `follow_up` step is not built (FOLLOWUP lane), so there is no case to observe.
- The other tenant on the shared Langfuse.

## Dependencies and blockers

B2b is the graph wiring on `feat/tr-graphwire`. It is unmerged. `FLOW_EXEC=graph` needs the Postgres overlay (deploy commit `d44067ee3`).

| Step | Needs |
|---|---|
| Call 1 file | `ai-agent-handles-a-call` writes `$DEMO_OUT/graph-demo-calls.json` (`{call1, call2}`). Run it first |
| 1 Two flows on the path | B2b (`1eafe00ef`) |
| 2 Graph steps, prompt per graph move | B2b (`1eafe00ef`) |
| 2 Engine proof, who approved, prompt, agent, tool and duration per node, in Explain's API | B2b (`359c30c69`, `CallExplain.graph`) |
| 3 `flow.node` spans | B2b (`359c30c69`). Without it the direct engine's `flow.transition` is shown |
| Engine shown on screen | BLOCKER B-ENGINE |
| The approver on screen in Explain | BLOCKER B-WHO. No screen renders the graph rows. The Audit log names the approver by review id only |
| Tool arguments, results, cost per node, latency of bank tools on screen | BLOCKER B-TIMELINE. `tool.call` spans with latency exist for connector tools only |
| Prompt approver and time per step | BLOCKER B-APPROVER |
| Source of a memory | BLOCKER B-MEMSRC |
| Audit log by call | BLOCKER B-AUDIT-ID: no call column or filter, no action rows, Verify chain checks the tool chain only |
| Operator telemetry screen | BLOCKER B-OPTEL |
| Follow-up case and its status | FOLLOWUP lane (`lane-followup-brief.md`) |

## State needed

- Call 1 has ended. Its memory job has run. No post-call review is expected: the reviewer prompt is only a candidate (`no_prompt`). The gap is listed under `missing`.
- A backup taken after call 1 (`results/backups`).
- Suspected bug: `scripts/backup.sh` verifies the `callstate-audit` volume root, while call-state writes to its `callstate/` subfolder, so its check may pass with 0 rows. The spec checks the same folder and fails unless the row count is above 0.
- `jq` and `perl` on the host. The main checkout's `.venv` and `.secrets/audit/callstate`.
- Langfuse is up. The console runs with the demo overlay (tool chain for Verify chain).

## Caller lines

None. No call is made.

## Owner steps

1. Run demos 1 to 3 ([run order](../demo.md#run-order)). This one reads call 1 of `ai-agent-handles-a-call`.
2. Run `scripts/backup.sh`.
3. Run this demo.
4. Do steps 5 and 6 of the [run order](../demo.md#run-order).

## State it changes and cleanup

| Change | Cleanup |
|---|---|
| Sign-in and `calls.watch` audit rows | None |
| `scratch/` in the case folder: two copies of the signed chain | Delete after the take |

The chain copies hold call ids and customer references. Keep the case folder private. The key is read in place and never copied or printed.

## Muted audio

No audio is captured.

## Model spend

$0. The demo makes no call, chat or model request. Console, Langfuse and audit reads are free. This is the same on the local profile. Nothing is booked in the spend ledger.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/explain-and-operate
scripts/demo_narration.sh explain-and-operate
cd e2e && DEMO_CONFIRM=1 DEMO_REPO=<main repo> perl -e 'alarm 1500; exec @ARGV' \
  npx playwright test -c demo/playwright.config.mjs --headed demo/explain-and-operate.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D demos/explain-and-operate/explain-and-operate-demo.mp4 \
  --seat console=$D/console.webm --seat langfuse=$D/langfuse.webm --seat audit=$D/audit.webm \
  --seat operator=$D/operator.webm --seat operate=$D/operate.webm
python3 scripts/check_demo_assets.py
```

## Before recording

- Do not record until B2b is deployed.
- Langfuse locators are not checked against source. Do one dry take first.

## Takes

| Run | Result |
|---|---|
| none | not recorded |
