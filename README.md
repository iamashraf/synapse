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

## What Synapse gives you

| Group | Feature | What you do or get | Code |
|---|---|---|---|
| Build | [Agents as data](docs/tech/design.md) | Define agents, flows, policies and guard profiles as versioned studio records. Sign them into a bundle. | `synapse/studio/` |
| Build | [LangGraph flows](docs/tech/flow-execution.md) | Write a flow as a document. It compiles to a `StateGraph` that call-state hosts. | `synapse/workers/flow_graph.py`, `synapse/callstate/graphhost.py` |
| Build | [Tools and MCP](docs/tech/call.md) | Connect tools. One typed runner gates every call. The MCP gateway is off by default. | `synapse/tools/`, `synapse/mcpserver/` |
| Build | [Knowledge](docs/3-build-by-hand.md) | Load documents. Agents answer with citations or refuse. | `synapse/knowledge/` |
| Build | [Memory](docs/ops/memory.md) | Remember callers across calls. Erase them on request. | `synapse/memory/` |
| Build | [Prompt releases](docs/3-prompt-releases.md) | Pass a prompt version through a gate. A person releases or rolls back. | `synapse/prompts/`, `synapse/evals/promote.py` |
| Run | [Voice pipeline](docs/tech/call.md) | Run calls on LiveKit with Silero VAD, Whisper STT, Kokoro TTS and turn detection. | `synapse/workers/agent.py` |
| Run | [Handoff to a person](docs/tech/handoff-escalation.md) | Move a call to another agent or a human with a state machine. | `synapse/escalation/` |
| Run | [Model routing](docs/2-models.md) | Map each role to a cloud or local model in `providers.toml`, with fallback. | `synapse/providers/`, `deploy/providers.toml` |
| Control | [Policy](docs/ref-module-map.md) | Deny every tool action by default. Each decision names its rule. | `synapse/policy/` |
| Control | [Guardrails](docs/4-security-checks.md) | Screen caller text in and agent text out, with masks and profiles. | `synapse/guard/` |
| Control | [Spend caps](docs/2-models.md) | Set budgets per scope in `providers.toml`. Read a per-call usage ledger. | `synapse/usage.py`, `deploy/providers.toml` |
| Control | [Observers](docs/tech/observers-interventions.md) | Score each call. Enable coach, flag or lock when you want them. | `synapse/control/` |
| Observe | [Observability](docs/tech/tracing.md) | Read one Langfuse trace per call with per-turn stage times. Grafana needs `stack.sh otel`. | `synapse/tracing.py`, `synapse/workers/turn_trace.py` |
| Observe | [Call story](docs/tech/tracing.md) | Read a call's evidence as a story, and ask the explain view why. | `synapse/callstate/story.py`, `explain.py` |
| Prove | [Red team](docs/4-security-checks.md) | Run 23 attack cases, graded on stored state. | `synapse/redteam/`, `redteam/attacks/` |
| Prove | [Evals and gate](docs/4-testing.md) | Gate a version on retrieval, answer and judge checks. A judge outage is never a pass. | `scripts/eval_gate.py`, `synapse/evals/` |
| Prove | [Prompt improvement](docs/3-prompt-releases.md) | Run GEPA offline, or the studio improve loop. Both post candidates and activate nothing. | `synapse/evals/gepa.py`, `synapse/loop/` |

Each row was checked by reading the code. Tests for each are in `tests/`.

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
