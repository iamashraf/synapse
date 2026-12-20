# Synapse

Multi-agent voice and chat with deterministic LangGraph flows on LiveKit, with guardrails, evals and traces.

Synapse shows how to build a multi-agent system whose control flow you can predict. A flow is data. It compiles to a LangGraph `StateGraph` whose edges come from the document's `on` table, and call-state runs it. LiveKit carries the voice. Agents, tools and policies are data too, built at runtime. A bank contact center is the sample use case, and you can replace it.

## See it

[![Chat call over the limit, traced in the console](docs/assets/demo-3-chat-traceability.gif)](demo-recording/3-chat-traceability.webm)

[Full recording (webm, 4.0 MB)](demo-recording/3-chat-traceability.webm). The clip (2 min) follows a chat call that hits a refund limit and is offered to a person, then reads it back in the console. It is a recording of a run, not a script in the repo. To place a call yourself, run `scripts/smoke_call` ([setup first](docs/1-start-cloud.md)).

## Results

| Result | Value | Command |
|---|---|---|
| Python tests collected | 26,175 | `.venv/bin/python -m pytest --collect-only -q \| tail -1` |
| Red-team attack cases | 23 | `ls redteam/attacks/*.json \| wc -l` |
| Speech to text, concurrency 1 | 0.85 s for 2.5 s of audio | `SYNAPSE_LOAD_SMOKE=1 .venv/bin/python -m pytest -m timing tests/test_load_speech.py` |
| Claude cost per test call | $0.0015 median (102 calls) | usage ledger, see [results](docs/ops/results.md) |

Limits: one host (macOS on Apple Silicon, Podman, Claude through `ant login` or local Ollama). The speech and cost rows come from [capacity.md](docs/ops/capacity.md) and were not re-run for this page. No concurrent-call ramp has run. All rows and their limits: [results.md](docs/ops/results.md).

## Try it

After the [first-time setup](docs/1-start-cloud.md), three commands:

```sh
STACK_DEMO=1 STACK_MTLS=1 STUDIO_USE_ANT_LOGIN=1 scripts/stack.sh up --test
scripts/smoke_call --check
scripts/smoke_call
```

`--check` places no call. With the stack down it prints this and exits 2:

```text
the stack is not up and healthy: scripts/stack.sh up --test
```

`--dry-run` lists the steps and exits 3:

```text
would check node, e2e/node_modules and scripts/stack.sh status, then run: node e2e/smoke-call.mjs
```

For local models, use the [local guide](docs/1-start-local.md).

## The problem

- **Handoffs:** the model asks, call-state decides. [Handoff and escalation](docs/tech/handoff-escalation.md).
- **Who watches:** observer agents score every live call, and staff can step in. [Observers](docs/tech/observers-interventions.md).
- **What is allowed:** tool actions are denied unless policy permits them. [Security](docs/tech/security.md).
- **What happened:** one trace per call and a call story. [Tracing](docs/tech/tracing.md).

## Architecture

![Synapse architecture: callers, guardrails, agents, tools, safety, observability and explainability](docs/diagrams/platform-architecture.svg)

- call-state is the control plane. It approves every handoff and checks every tool action against policy.
- Guard in quotes caller words as untrusted text. Guard out checks each sentence before it is spoken.
- A flow document compiles to one LangGraph graph per flow and hash. Call-state hosts it and shares it across calls.
- Observer agents and staff watch the same call and can step in.
- Release gates and a signed bundle decide which versions run.

```mermaid
flowchart LR
  D[Flow document<br/>steps and on table] --> C[Compiled StateGraph<br/>one per flow and sha]
  C --> H[call-state host<br/>decides each move]
  H --> W[Worker<br/>follows the position]
```

Read it by number: [how to read the diagram](docs/architecture.md#how-to-read-the-readme-diagram). More views: [architecture](docs/architecture.md), [technical pages](docs/tech/index.md). Interactive: [platform-architecture.html](docs/diagrams/platform-architecture.html).

## AI constructs

| Construct | What it does | Where | Verified by |
|---|---|---|---|
| [Agents as data](docs/tech/design.md) | Agents, flows, policies and guard profiles are versioned studio records, signed into a bundle | `synapse/studio/` | `test_studio_lifecycle.py`, `test_studio_bundle.py` |
| [Prompt releases](docs/3-prompt-releases.md) | Prompt versions pass a gate, then a person releases or rolls back | `synapse/prompts/`, `synapse/evals/promote.py` | `test_prompt_states.py`, `test_promote.py` |
| [LangGraph flows](docs/tech/flow-execution.md) | Compile a flow to a `StateGraph`, host it in call-state, move by resume | `synapse/workers/flow_graph.py`, `synapse/callstate/graphhost.py` | `test_flow_graph_compile.py`, `test_callstate_graph_e2e.py` |
| [Voice pipeline](docs/tech/call.md) | LiveKit session with Silero VAD, Whisper STT, Kokoro TTS and turn detection | `synapse/workers/agent.py` | `test_early_stt.py`, `scripts/smoke_call` |
| [Tools and MCP](docs/tech/call.md) | One typed runner gates every connector call. The MCP gateway is off by default | `synapse/tools/`, `synapse/mcpserver/` | `test_connector_tools.py`, `test_mcp_server.py` |
| [Policy](docs/ref-module-map.md) | Default-deny rules decide each tool action and name the rule | `synapse/policy/` | `test_policy_engine.py`, `test_callstate_policy.py` |
| [Guardrails](docs/4-security-checks.md) | Guard screens caller text in and agent text out, with masks and profiles | `synapse/guard/` | `test_guard_floor.py`, `test_guard_levels.py` |
| [Red team](docs/4-security-checks.md) | 23 attack cases graded on stored state | `synapse/redteam/`, `redteam/attacks/` | `test_redteam_format.py`, `test_redteam_forced.py` |
| [Evals and gate](docs/4-testing.md) | Retrieval, answer and judge checks gate a version. A judge outage is never a pass | `scripts/eval_gate.py`, `synapse/evals/` | `test_eval_gate.py`, `test_sim_caller.py` |
| [Knowledge](docs/3-build-by-hand.md) | Hybrid search answers with citations or refuses | `synapse/knowledge/` | `test_knowledge_check.py`, `test_knowledge_citations.py` |
| [Memory](docs/ops/memory.md) | Remembers callers across calls, with erasure | `synapse/memory/` | `test_mem0_store.py`, `test_memory_erasure.py` |
| [Handoff to a person](docs/tech/handoff-escalation.md) | A state machine moves a call to an agent or a human | `synapse/escalation/` | `test_escalation_engine.py`, `test_callstate_graph_hitl.py` |
| [Observers](docs/tech/observers-interventions.md) | Score each call. Coach, flag or lock only when an operator enables them | `synapse/control/` | `test_observer_mounts.py`, `test_hitl_observer_stays.py` |
| [Observability](docs/tech/tracing.md) | One Langfuse trace per call, per-turn stage times. Grafana needs `stack.sh otel` | `synapse/tracing.py`, `synapse/workers/turn_trace.py` | `test_callstate_call_trace.py`, `scripts/check_trace_completeness.py` |
| [Call story](docs/tech/tracing.md) | Joins a call's evidence into a story and an explain view | `synapse/callstate/story.py`, `explain.py` | `test_call_story.py`, `test_callstate_explain.py` |
| [Model routing](docs/2-models.md) | `providers.toml` maps each role to a cloud or local model, with fallback | `synapse/providers/`, `deploy/providers.toml` | `test_providers_config.py`, `test_providers_gating.py` |
| [Prompt improvement](docs/3-prompt-releases.md) | GEPA is an offline CLI. The studio improve loop posts candidates. Neither activates anything | `synapse/evals/gepa.py`, `synapse/loop/` | `test_gepa.py`, `test_loop_proposer.py` |
| [Spend caps](docs/2-models.md) | Budgets per scope in `providers.toml`, and a per-call usage ledger | `synapse/usage.py`, `deploy/providers.toml` | `test_providers_gating.py`, `test_console_cost.py` |

Each row was checked by reading the code. The listed tests exist in `tests/`; they were not run for this page.

## Built with

| Job | Tool | What it does in Synapse |
|---|---|---|
| Agent flows | [LangGraph](https://docs.langchain.com/oss/python/langgraph/overview) | Each flow is a graph, compiled and checked before it ships; interrupts pause for a person |
| Real-time voice | [LiveKit Agents](https://docs.livekit.io/agents/) | Runs the agents inside live calls over WebRTC |
| Tool access | [MCP](https://modelcontextprotocol.io/specification/latest) | One gateway between agents and the apps they use |
| Models | [Claude](https://platform.claude.com/docs), [Ollama](https://docs.ollama.com/) | A model per role, in the cloud or on your machine |
| Memory | [Mem0](https://docs.mem0.ai/) on [Qdrant](https://qdrant.tech/documentation/) | Remembers callers across calls, with erasure |
| Knowledge | SQLite FTS5 + [BGE](https://huggingface.co/BAAI/bge-small-en-v1.5) | Hybrid search that answers with citations or refuses |
| Tracing and evals | [Langfuse](https://langfuse.com/docs/observability/overview), [OpenTelemetry](https://opentelemetry.io/docs/) | One trace per call across every service, plus eval scores |
| Speech | [Whisper](https://arxiv.org/abs/2212.04356), [Kokoro](https://huggingface.co/hexgrad/Kokoro-82M), [Silero VAD](https://github.com/snakers4/silero-vad), [WeSpeaker](https://arxiv.org/abs/2210.17016) | Hears the caller, speaks back, detects turns, checks voiceprints |

## Known gaps

- Runs only on macOS with Podman on Apple Silicon. The GitHub `ci` workflow is disabled, so run `scripts/ci_local.sh`.
- No SSO, and a release needs no second approver.
- The bank tools are built into call-state rather than behind MCP.
- `promote` and `regate` record eval results you supply. They do not run the evals.
- Chat sessions and the knowledge index live in memory.

## Docs

- [All guides](docs/README.md)
- [One call, start to finish](docs/ref-call-path.md#one-call-start-to-finish), [architecture views](docs/architecture.md), [technical pages](docs/tech/index.md)
- [Human in the loop](docs/3-human-in-the-loop.md), [module map](docs/ref-module-map.md), [observability](docs/ops/observability.md)
- [Further reading](docs/ref-further-reading.md), [QUIC mode](docs/ref-quic-mode.md)

## License

Apache-2.0, see [LICENSE](LICENSE). Third-party code and models keep their own licences: [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md), [model attributions](docs/ref-model-attributions.md).
