# Build it by voice

> Status: not recorded, no live dry run. Only the editor chapters are written (`DEMO_EDITOR_ONLY=1`). The voice build is blocked (A-STORE, A-SCHEMA2).

An admin finishes a call flow with agents, tools and typed state (values the flow remembers during one call). The save compiles it into a LangGraph graph. The admin publishes it and points "Lost or stolen card" at it, ready for [ai-agent-handles-a-call](../ai-agent-handles-a-call/README.md).

Without `DEMO_EDITOR_ONLY=1` the spec stops at the start and names the two blockers. The voice chapter exists as `voiceChapter` in the spec and nothing calls it.

## Seats

| Seat | Who | Video |
|---|---|---|
| admin | Console, the `demo-admin-sup` role | one video |

## Chapters (planned)

| Chapter | On screen |
|---|---|
| Open | Title cards |
| 1 Agents, tools and people | `demo_graph_flow` newest version; lost_card's tools on Parameters; the review step; the call step to `general_line` |
| 2 Typed state | State panel; new key `frozen` (Yes or no, Stays on); freeze step, `ok` connection, Set a key `frozen` = Yes |
| 3 Check and compile | Save draft, "No problems", "Graph picture (Mermaid)" |
| 4 What it can answer from | The approved braille statements document |
| 5 Publish | Publish dialog, gate checks |
| 6 Point a number | Lines page, "Lost or stolen card" switched to the new version |

The spec asserts that the saved version's state and the freeze step's set equal `e2e/demo/graph-demo-flow.json`. It publishes only when the editor shows that version's SHA-256.

## What it does not show

- Building or editing the flow by voice.
- A call on the flow. That is the next demo.
- A drawn graph. The picture is Mermaid text.

## Dependencies and blockers

| Step | Needs | Evidence |
|---|---|---|
| Voice build reaches the editor | BLOCKER A-STORE | The builder chat drafts Studio flows, published through the signed bundle. The editor, compile check, graph picture, publish gate and Lines work on the shell registry. `synapse/flow/lines.py:60` (source `studio` vs `shell`). Studio publish never writes `flows/registry.json`; `/flows` lists only that registry (`flows_api.py:560-572`); binding a Studio-only flow is refused `unknown_version` (`flows_api.py:793-805`) |
| Voice build of a typed graph | BLOCKER A-SCHEMA2 | Builder guidance is schema 1 only: `synapse/studio/assistant/tools.py:261` (`FLOW_EXAMPLE`); `FLOW_NOTE` says nothing of state, set, when or call. Studio validation passes no call resolver and runs no compile check (`synapse/studio/service.py:61-75`) and returns no picture (`staging.py:135-158`) |
| Voice input works | Not re-checked | Seen 2026-11-30: stt-relay missing (transcribe 503) and the builder hit its 8 tool call cap before `draft.propose` (retired demo build-a-flow-by-voice, archived at `~/notes/synapse/repo-docs-archive/demos/demos/build-a-flow-by-voice/README.md`) |
| Builder model | Anthropic access | Always Anthropic, also under `SYNAPSE_MODEL_PROFILE=local` (`synapse/studio/assistant/worker.py:285-290`, `providers.local.toml:74`). Whisper speech to text is local |
| Prompt change versioned, gated, reviewed, approved | Not scripted yet | The console cannot create a prompt (`prompts_api.py:160-441`: list, diff, feedback, promote, rollback). A candidate comes from `synapse.prompts.states.add_candidate`; the gate runs off-console (`measure_tokens`, `pytest -m claude tests/test_session_live.py`, `python -m synapse.evals.promote`). Promote needs a fresh password, a second admin for R1, and stays "pending rollout" until the image is rebuilt. The retired prompt-promotion-gate spec (archive) films the off-console part as terminal screens |
| 5 Publish | Deploy flag `FLOW_EXEC=graph` (set at the B2b redeploy) | Without it a schema 2 flow is refused with `graph_engine_off` (`synapse/flow/gate.py`) |

## State needed

- The live demo stack, its console started with `FLOW_EXEC=graph`.
- `general_line` has a published version.
- An approved document with "braille" in its title.
- "Lost or stolen card" does not already run `demo_graph_flow`.
- `DEMO_FLOWS_DIR` points at the live stack's `flows/`. The spec backs it up before the first write and refuses without it.

## Caller lines

None. The voice chapter would need a builder WAV, `add-frozen`, which does not exist yet.

## Owner steps

1. Run this before `ai-agent-handles-a-call`.
2. After both: put the number back (see cleanup).

## State it changes and cleanup

| Change | Lasts | Cleanup |
|---|---|---|
| A seed draft of `demo_graph_flow` (the demo flow without `frozen` and its set) | For good (versions are append-only) | None |
| A saved version, then published; the previous published version is retired | For good | None |
| "Lost or stolen card" moved to `demo_graph_flow` | Until put back | Lines page, using `$DEMO_OUT/graph-demo-line.json`. The spec does not restore it |
| `$DEMO_OUT/graph-demo-line.json`, the number's old binding | Until deleted | Delete after the restore. A stale file that disagrees with the number makes the spec refuse |

Seed rule: unless the newest version already equals the seed, the spec saves the seed as a new draft on top. So a retake after a full take needs no manual step.

## Muted audio

None: there is no call. The owner's login is blurred on screen.

## Model spend

- Editor chapters (`DEMO_EDITOR_ONLY=1`): $0. Validate, compile check and the gate's walk run locally.
- Voice chapter, once A-STORE and A-SCHEMA2 close: one builder turn is about 34k tokens (2026-11-30 session), about $0.005 on claude-haiku-5-5; book $0.02 for up to three turns. Whisper is local. The builder is Anthropic only: on the local profile it is refused.
- A prompt change through the gate, if added: up to 60,000 tokens on claude-haiku-5-5, about $0.01 to $0.03 per gate run.

## Reproduce

```sh
export DEMO_OUT=$HOME/synapse-run/demo-out D=$HOME/synapse-run/demo-out/build-a-graph-flow
scripts/demo_narration.sh build-a-graph-flow
cd e2e && DEMO_CONFIRM=1 DEMO_EDITOR_ONLY=1 DEMO_FLOWS_DIR=<main repo>/flows DEMO_ROSTER=<main repo>/secrets/demo-roster.md \
  perl -e 'alarm 900; exec @ARGV' npx playwright test -c demo/playwright.config.mjs --headed demo/build-a-graph-flow.spec.mjs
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
