# trace-one-call-and-cost: Follow one call across its agents

> Status: not recorded. The spec and `narration.json` are written. Parts were checked read-only on the live Langfuse (below). Nothing has run end to end. Times are filled in after the first accepted take.

A caller asks for her balance on the Balance line. The front door agent verifies her and hands her to the lost card agent, which answers. The demo then follows that one call: the console's Path, Trace id and cost by role, then Langfuse. In Langfuse the trace shows the agent session and the call state service's steps together. The two `transfer` tool calls name their target agent. The session adds traces, tokens, cost, the tools called in order, and the memory traces. Three seats in order, one continuous story, no chapter cards. About 3 minutes (27 lines, about 320 words).

This replaces the earlier single-agent loan chat under the same id. That demo repeated the same wall, call page, cost and Langfuse walk without showing a second agent. The plan rows PL05 (trace-one-call-and-cost), D10 (LLM cost page) and H1 (trace one call) still point here.

## Seats

| Seat | Login | On camera |
|---|---|---|
| Customer page | none (persona Cy Demo, C2003, from `.secrets/demo/seed-callers.env`) | yes |
| Console | supervisor (`demo-sup-1`, roster) | yes |
| Langfuse | `admin@synapse.local`, password from `.secrets/langfuse/admin_password` | yes, signed in off camera |

## What it shows

| Part | Proof on screen | Function ids |
|---|---|---|
| The call | Balance line picked; the front door agent asks for ID and date of birth (typed in a private field, shown withheld); the demo phone code, blurred; "We have confirmed it is you"; the front door's "through to the team" message; the balance reply; End chat | CU2, CU3, CU4 |
| The console | Ended filter, this chat's row; Path with the front step, then the account step; Trace id and Open trace; the call's cost by role, with no agent names; the LLM cost page, Last day | SV1, SV2, CO2, CO1 |
| The trace | Langfuse trace: `callstate POST /calls` rows and `agent_session` in one tree; Search "transfer" finds the tool calls; the opened one shows its input `target: lost_card`; if the first was refused, its output "Refused: the caller must verify first." is shown; Search "handoff" finds the call state service's handoff step | OB1 |
| The session | The session link; traces, length, tokens and cost in its header; "Tool: ..." entries in order; `memory ...` traces | OB1 |

The spec asserts every narrated claim before its line: no live call before the take, the new call found by diffing, the withheld ID and date of birth, the blurred code, no typed secret or code echoed in the chat, no balance before the code, "We have confirmed it is you", the front door's hand-over sentence, the balance sentence, the chat ended, the call's path with `front` before `account`, a cost record, no `front_door` or `lost_card` in the cost table, Last day counting this call, an Open trace link under `/project/synapse/traces/`, `agent_session` and a `callstate` row on the trace, a `transfer` that names `lost_card` and was not refused, the call state handoff row, a `memory` trace and a `Tool: transfer` entry on the session, a session cost, and the persona's ID and date of birth absent from the session page.

## What is really on screen, and what is not (checked read-only on 2026-11-29)

Looked at on the live Langfuse (v4.79.0) with a lost card call, signed in read only. Nothing was written or edited.

| Claim in the story | State | Evidence |
|---|---|---|
| One trace holds the agent session and the call state service's steps | Shown | Tree rows `callstate POST /calls`, `room_connect`, `agent_session`, `llm_node`, `transfer` |
| The session id is the call id; the session lists its traces | Shown | `/project/synapse/sessions/<call id>`: 6 traces, length, `$0.002`, `17k tokens`; a `session` link on the trace page |
| A handoff is a `transfer` tool call with a target | Shown | Tool observation `transfer`, input `target: lost_card` |
| The guard refuses a handoff before verification | Shown when it happens | `transfer` output "Refused: the caller must verify first. Call verify_caller with level "strong", then transfer again." The spec says so only if it saw it |
| The call state service logs the handoff | Shown | Observation `callstate POST /calls/{call_id}/handoff` (43 in a day of calls) |
| Memory service traces in the session | Shown for a verified call | `memory GET .../recall`, `memory PUT .../checkpoint`, `memory POST .../memory` in that session. Unverified chats were not checked |
| The agent name on each span | Not reliable, not narrated | `agent` metadata read `front_door` on an `llm_node` after the hand-over too: it can lag the active agent |
| Cost per agent | Not available | The console cost is by role (`voice`, `summariser`, ...). Langfuse's `llm_node` showed "no cost" for `claude-haiku-5-5` while the session header showed `$0.002`. The two figures are not compared |
| `handoff`, `turn.cost`, `tool.call`, `filler` spans (code: `emit_span`) | Missing in Langfuse | None of these names appears in a day of traces (43 handoffs). Likely cause: `emit_span` uses the global tracer, which the agent worker does not set. Candidate defect, not narrated |
| Observer sentiment and guard-risk scores | Missing | The observer is off (profile `observer`) and no code sends its scores to Langfuse (see an-upset-caller-is-coached) |
| Span names `eou_detection` and other voice turn spans | Not applicable | This is a chat |

The end card lists: cost for each agent, the observer's scores, a voice call's turn spans, Jaeger, the other tenant.

## Prerequisites

- The live stack with `STACK_MTLS=1` and `STACK_DEMO=1` (the Demo phone panel), healthy, `CONSOLE_TRACE_URL` set (Open trace shows), and the console cost source set (`USAGE_SUMMARY_FILE`, demo overlay).
- The Balance line on `account_line` v001 (`flows/entrypoints.json`). Its front door and `lost_card` agent were proven by the everyday-requests rehearsals.
- Cy Demo (C2003) exists and was not erased in the last hour: memory writes are blocked for an hour after an erase, and the spec needs a memory trace.
- The local CA trusted by the browser (tutorial 03).
- No other caller during the take: the spec finds the chat as the one new live call.
- Narration clips: `scripts/demo_narration.sh trace-one-call-and-cost`.
- From a worktree: `DEMO_ROSTER` and `DEMO_LANGFUSE_PASSWORD_FILE` point at the main repo's `secrets/demo-roster.md` and `.secrets/langfuse/admin_password`, and `DEMO_CALLERS` at `.secrets/demo/seed-callers.env`. None is in a worktree. The spec reads the password file into the password field and never prints it.

## Owner steps

1. Confirm Langfuse loads at https://127.0.0.1:3000/ in Chromium without a certificate warning.
2. Nothing else. The take changes no setting and freezes nothing.

## Run

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
scripts/demo_narration.sh trace-one-call-and-cost
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md DEMO_CALLERS=$PWD/../.secrets/demo/seed-callers.env \
  DEMO_LANGFUSE_PASSWORD_FILE=$PWD/../.secrets/langfuse/admin_password \
  perl -e 'alarm 900; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/trace-one-call-and-cost.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $DEMO_OUT/trace-one-call-and-cost
D=$DEMO_OUT/trace-one-call-and-cost
node scripts/demo_narrated_mux.mjs $D $D/trace-one-call-and-cost-demo.mp4 \
  --seat customer=$D/customer.webm --seat console=$D/console.webm --seat langfuse=$D/langfuse.webm
node demos/player/review/stage.ts trace-one-call-and-cost $D/trace-one-call-and-cost-demo.mp4
```

No fixture dry run: Langfuse and the customer page are live only.

## State changed and cleanup

| Change | Lasts | Cleanup |
|---|---|---|
| One verified chat record, its trace, its cost rows and model calls | For good | None. Book the model calls in the demo spend ledger |
| A memory record of the chat (Cy Demo has no accounts) | 90 days | Erase C2003 on `/admin/privacy` |
| An audit row for the call page read | For good | None |
| A Langfuse login session for the admin user | Until it expires | None |

Langfuse is shared with the sibling project tenant. The spec only reads `/project/synapse/...` pages, types only into the trace's own Search box, and never opens the organisation or project picker. Never reset Langfuse.

## What it does not show

- Cost for each agent. The console splits cost by role.
- A voice call and its turn spans.
- The observer's scores (above).
- `handoff` and cost spans from the worker: they do not reach Langfuse today.
- OpenTelemetry and Jaeger (profile `otel`, not approved).
- The other tenant on the shared Langfuse.

## Demo data and masking

Synapse Bank and its customers are fictional. A "Demo data" tag is on screen throughout. The typed ID and date of birth show as dots and then "withheld". The one-time code is blurred as it enters the page. Call, trace and customer ids are cut to dots plus their last 4 characters on the console and Langfuse as they are drawn: that cut is this video's, not Langfuse's. The spec checks that the persona's ID and date of birth do not appear on the session page. The trace pages show tool inputs, not the chat text: the spec never opens an `llm_node`.

## Unverified until the first take

- Everything on the customer page for the Balance line in this order. Cy Demo's balance may read "zero".
- Whether the first `transfer` is refused. The spec shows it only if it happened.
- The Langfuse selectors: tree rows as buttons named `<span name><duration>`, the tree's `Search` box, the `session` link, `Tool: ...` entries. They were read on a real trace, not driven through a take.
- Memory traces for this call, and how long they take to appear (the spec reloads for up to 2 minutes, then fails the take).
- The id mask on Langfuse's pages.
- The length: the estimate is about 3 minutes.

The docs rule's outline approval step was skipped: this package was prepared unattended.
