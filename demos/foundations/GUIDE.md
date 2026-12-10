# Foundations

Redo the demo by hand. Sign in to http://127.0.0.1:8900/ as `demo-admin-sup` (password in `secrets/demo-roster.md`). Ids are lowercase letters and underscores, and can never be reused. Tool ids take no digits.

## 1. Read the MCP server list

1. Tools, panel "MCP servers". Server `sample` shows Reachable with the tools `rate`, `branch_hours` and `loan_status`.
2. The list is read only. An operator registers servers from the shell.

## 2. Tool

1. Workflows, New, Tool. Enter an id, Create draft.
2. Title `Exchange rate lookup`, identity level `Not verified`, kind `MCP tool`.
3. MCP server `sample`, tool on that server `rate`. Untick "It can change data".
4. Add input `currency`, allowed pattern `[A-Z]{3}`. Add result fields `currency` and `rate`.
5. Save draft, Test draft, Publish.
6. In Versions: Run gate, Promote to test, Promote to live (asks for your password). A tool's gate runs code checks only. If the gate stays "Waiting", reload.

## 3. Guardrail and policy

1. Workflows, New, Guardrail. Screening level `Strict`, check before `Every reply`, blocked topic `legal_advice`, refusal wording `Out of scope`, longest reply `2`, hand to a person when `caller_asks_for_person`.
2. Save draft, Test draft, Publish, then the same four release steps as the tool.
3. Workflows, New, Policy. Where it applies: one specialist (`opening_times_helper`). Add condition: `Most uses per call`, an action, number `3`. A policy can only narrow what is allowed. Release it the same way.

## 4. Knowledge

1. Documents, Upload a document. Pick a small `.md` file (lowercase name with dashes), audience `Everyone`, topic `Payments`, Upload as draft.
2. Open the draft, Approve. The page shows the approver and a hash of the text.

## 5. Specialist agent

1. Specialist agents, New agent. Enter an id.
2. Title, responsibility, what it does, how it speaks. Tick the new tool. Guardrail: the new one. Identity `Not verified`.
3. Edit definition, Add test scenario: the caller asks "What is the euro rate?". Give a tool result as `{"<tool id>":"{\"currency\":\"EUR\",\"rate\":\"1.08\"}"}`. Avoid long digit strings: the console hides them and then blocks editing.
4. Expect the wrong thing on purpose: "Gives the euro rate: about 2.50 US dollars." Save draft, Test draft, Publish, Run gate (about a minute, three trials). It fails. Open the scenario under Model evals and read each judge reason.
5. Fix the expectation to "about 1.08 US dollars". Save draft, Test draft, Publish (v2), Run gate. It passes. Open the scenario: caller line, tool result, reply, judge verdict and reason, models and tokens.
6. Promote to test, Promote to live.

A specialist with no scenario passes the gate on code checks only. Model evals then shows Not run.

## 6. The record

1. Workflows, filter by kind: the other tools and agents built the same way show with their gate results. Open one tool: History lists Published, Gate run, Promoted to test, Promoted to live.
2. Audit log, Action `studio.gate`, Apply filters. Then `studio.promote_live`.

## Record the take

Run from the repo root. The extra tools and agents of part 6 are built once, off camera, with `DEMO_PRESEED=1` (ids `fnd_hours`, `fnd_loan`, `fnd_hours_helper`, `fnd_loan_helper`; set `DEMO_EXTRA_SFX` to build another set).

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out
PKI_DIR=$PWD/.pki/live/agent-client scripts/demo_narration.sh foundations
cd e2e && DEMO_CONFIRM=1 DEMO_ROSTER=$PWD/../secrets/demo-roster.md DEMO_FLOWS_DIR=$PWD/../flows \
  perl -e 'alarm 2400; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/foundations.spec.mjs
cd .. && node scripts/demo_split_seats.mjs $DEMO_OUT/foundations admin
```

A studio id is never free again, so each take sets `DEMO_SUFFIX` (letters, e.g. `_b`). `DEMO_ONLY=tool,guard,policy,know,agent,rest,audit` records only those parts.

Each narrated click starts at its line's `actAt` (seconds into the clip, in `narration.json`, set from the clip's word timings). After the take, check every cue in `cues.json`: `act - start` is at least `actAt`, and there is at least 0.8 s of quiet before the next line.
