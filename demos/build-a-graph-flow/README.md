# Build a graph flow

> Status: not recorded, no live dry run. The clicked build and its test chat are written (`DEMO_EDITOR_ONLY=1`). The voice build is blocked (A-STORE, A-SCHEMA2).

An admin finishes a call flow with agents, tools and typed state (values the flow remembers during one call). The save compiles it into a LangGraph graph. The admin reads each agent's prompt record, publishes, points "Lost or stolen card" at the flow, tests it in a chat and reads the call's explanation. Then it is ready for [ai-agent-handles-a-call](../ai-agent-handles-a-call/README.md).

Without `DEMO_EDITOR_ONLY=1` the spec stops at the start and names the two blockers. The voice chapter exists as `voiceChapter` in the spec and nothing calls it.

## Seats

| Seat | Who | Video |
|---|---|---|
| admin | Console, the `demo-admin-sup` role | one video |

## Chapters (planned)

| Chapter | On screen | Observed |
|---|---|---|
| Open | Title cards | |
| 1 Agents, tools and people | lost_card's tools; `order_review` and `order_confirm` (the replacement order; the freeze has no review); the call step's "Flow to call"; an approved document | Ticked tools, `general_line`, the document row |
| 2 Typed state | New key `frozen`; `freeze` sets it on `ok`; the route on `freeze_confirm` "no" | State panel, the set, the route (`declines` to `human`) |
| 3 Check and compile | Save draft | "No problems", "Graph picture (Mermaid)" |
| 4 Prompt versions | Prompts page: front_door, lost_card, general_help | Active version, file hash, change time, gate, release history |
| 5 Publish | Publish dialog | Gate checks list |
| 6 Point a number | Lines: "Lost or stolen card" | The line's row |
| 7 Test it | Caller simulator, one typed question, End chat, then `/wall/<call id>` | The reply, Flow and version, Path taken, Prompt in use, Flow steps, cost |

The number moves before the test because the simulator calls a phone number. There is no test-only number, so a public one runs the flow during the test.

The spec asserts that the saved version's state and the freeze step's set equal `e2e/demo/graph-demo-flow.json`. It publishes only when the editor shows that version's SHA-256.

## What it does not show

- Building or editing the flow by voice.
- A verified caller, a freeze or a person's approval on the flow. That is the next demo.
- A prompt change. See "Not scripted: changing a prompt".
- Who approved the active prompts, unless the console released them (B-APPROVER).
- A drawn graph. The picture is Mermaid text.

## Dependencies and blockers

B2b is the graph wiring on `feat/tr-graphwire`. It is unmerged. `FLOW_EXEC=graph` needs the Postgres overlay (deploy commit `d44067ee3`).

| Step | Needs | Evidence |
|---|---|---|
| Voice build reaches the editor | BLOCKER A-STORE | The builder chat drafts Studio flows, published through the signed bundle. The editor, compile check, graph picture, publish gate and Lines work on the shell registry. `synapse/flow/lines.py:60` (source `studio` vs `shell`). Studio publish never writes `flows/registry.json`; `/flows` lists only that registry (`flows_api.py:560-572`); binding a Studio-only flow is refused `unknown_version` (`flows_api.py:793-805`) |
| Voice build of a typed graph | BLOCKER A-SCHEMA2 | Builder guidance is schema 1 only: `synapse/studio/assistant/tools.py:261` (`FLOW_EXAMPLE`); `FLOW_NOTE` says nothing of state, set, when or call. Studio validation passes no call resolver and runs no compile check (`synapse/studio/service.py:61-75`) and returns no picture (`staging.py:135-158`) |
| Voice input works | Not re-checked | Seen 2026-11-30: stt-relay missing (transcribe 503) and the builder hit its 8 tool call cap before `draft.propose` (retired demo build-a-flow-by-voice, archived at `~/notes/synapse/repo-docs-archive/demos/demos/build-a-flow-by-voice/README.md`) |
| Builder model | Anthropic access | Always Anthropic, also under `SYNAPSE_MODEL_PROFILE=local` (`synapse/studio/assistant/worker.py:285-290`, `providers.local.toml:74`). Whisper speech to text is local |
| Prompt change versioned, gated, reviewed, approved | Not scripted | The console cannot create a prompt (`prompts_api.py`: list, diff, feedback, promote, rollback). The gate runs off-console and spends credit. Promote needs a fresh password, a second admin for a safety-critical version, and stays "pending rollout" until the image is rebuilt |
| 4 Who approved the active prompt | BLOCKER B-APPROVER | `GET /api/prompts/<agent>` returns `releases` for console releases only, and `approval` for candidates only. The registry's current active versions came from `gate promote` or a seed |
| 7 Test chat on the graph | B2b | The call record, path and Explain for a graph-hosted call |
| 7 Engine proof and prompt per node, in Explain's API | B2b | `359c30c69`: `CallExplain.graph` rows carry node, agent, duration and `prompt.prompt_version` |
| 7 Engine shown on a screen | BLOCKER B-ENGINE | No console screen renders the graph rows. "Flow engine" is `direct` or `langgraph`, from the worker audit |
| Design a `follow_up` human step (unrecognised debit case) | FOLLOWUP lane, not built | The editor has no such step type. Design: `lane-followup-brief.md` |
| 5 Publish | Deploy flag `FLOW_EXEC=graph` (Postgres overlay, `d44067ee3`) | Without it a schema 2 flow is refused with `graph_engine_off` (`synapse/flow/gate.py`) |

## Not scripted: changing a prompt

A person does this in a throwaway worktree. Commands are from the retired prompt-promotion-gate demo (git `38a20bea9`).

1. Add a candidate with `synapse.prompts.states.add_candidate`. Frozen sections must not change.
2. Count its tokens (`measure_tokens`).
3. Run `PROMPT_UNDER_TEST=<agent>/<version> .venv/bin/python -m pytest -m claude -v tests/test_session_live.py -k "<agent> and held_out"`, then `red_team`. Paid.
4. Run `.venv/bin/python -m synapse.evals.promote <agent> <version> --held-out pass --red-team pass`, each flag from its test. Paid.
5. Review and approve in the console instead of step 4's promotion: run step 4 with `--record-only`, then on the Prompts page press "Request release". A second person presses "Approve and release". Both enter their password again. This path writes the `prompt_approvals` rows.
6. Commit `prompts/registry.json`, rebuild the worker image and recheck. Promote never runs git.

## State needed

- The live demo stack with the Postgres overlay, which sets `FLOW_EXEC=graph`.
- `general_line` has a published version.
- An approved document with "braille" in its title.
- "Lost or stolen card" does not already run `demo_graph_flow`.
- `DEMO_FLOWS_DIR` points at the live stack's `flows/`. The spec backs it up before the first write and refuses without it.

## Caller lines

None. The voice chapter would need a builder WAV, `add-frozen`, which does not exist yet.

## Owner steps

1. Run this first ([run order](../demo.md#run-order)).
2. Put the number back after the fourth demo (see cleanup).

## State it changes and cleanup

| Change | Lasts | Cleanup |
|---|---|---|
| A seed draft of `demo_graph_flow` (the demo flow without `frozen` and its set) | For good (versions are append-only) | None |
| A saved version, then published; the previous published version is retired | For good | None |
| One test chat: a call record and a `sim.create` audit row | For good | None |
| "Lost or stolen card" moved to `demo_graph_flow` | Until put back | Lines page, using `$DEMO_OUT/graph-demo-line.json`. The spec does not restore it |
| `$DEMO_OUT/graph-demo-line.json`, the number's old binding | Until deleted | Delete after the restore. A stale file that disagrees with the number makes the spec refuse |

Seed rule: unless the newest version already equals the seed, the spec saves the seed as a new draft on top. So a retake after a full take needs no manual step.

## Muted audio

None: the test call is a typed chat. The owner's login is blurred on screen.

## Model spend

Method: requests times about $0.0005 each on claude-haiku-5-5.

| Part | Requests | Cost |
|---|---|---|
| Chapters 1 to 6 | none (validate, compile and the publish gate run locally) | $0 |
| Test chat | about 2 agent, 3 observer and 3 once-per-call jobs | about $0.004 |
| Voice chapter (blocked) | one builder turn, about 34k tokens | about $0.005 a turn |
| Prompt gate (not scripted) | up to 60,000 tokens | $0.01 to $0.03 |

Total per run: about $0.004. On the local profile the test chat is $0 and the builder is refused. Whisper is local.

The spec books $0.004 with `spend_gate.py` before its first page load and refuses if the gate does. Ledger: `$DEMO_SPEND_LEDGER`, else `~/notes/synapse/sdd/reports/demo-spend.md`. `DEMO_STOP_BEFORE_YES=1` stops after chapter 4: a draft is saved, nothing is published, no number moves, no model call, nothing booked.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/build-a-graph-flow
scripts/demo_narration.sh build-a-graph-flow
cd e2e && DEMO_CONFIRM=1 DEMO_EDITOR_ONLY=1 DEMO_FLOWS_DIR=<main repo>/flows DEMO_ROSTER=<main repo>/secrets/demo-roster.md \
  perl -e 'alarm 1200; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/build-a-graph-flow.spec.mjs
cd .. && node scripts/check_demo_gaps.mjs $D
node scripts/demo_narrated_mux.mjs $D demos/build-a-graph-flow/build-a-graph-flow-demo.mp4
python3 scripts/check_demo_assets.py
```

## Before recording

- Rehearse once. No locator here has run against a live console.
- The two demos pick the document differently. This one wants "braille" in the title. `ai-agent-handles-a-call` wants a cited id starting `braille-statements`.
- If the server rewrites a saved graph, each take adds one more seed version. Harmless.

## Takes

| Run | Result |
|---|---|
| none | not recorded |
