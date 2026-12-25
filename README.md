# Synapse

Multi-agent voice and chat with deterministic LangGraph flows on LiveKit, with guardrails, evals and traces.

You write each conversation as a flow document. Synapse turns it into a LangGraph graph, so every handoff and tool call follows a path you can read in advance and replay afterwards. Agents, tools and policies are data you change at runtime, not code. A bank contact center is the sample use case, and you can replace it.

## The problem

- **Handoffs:** the model asks, call-state (the service that owns each call's record) decides.
- **Who watches:** observer agents score every live call, and staff can step in.
- **What is allowed:** tool actions are denied unless policy permits them.
- **What happened:** one trace per call, and a call story you can read back.

## See it

[![Chat call over the limit, traced in the console](docs/assets/demo-3-chat-traceability.gif)](demo-recording/3-chat-traceability.webm)

[Full recording (webm, 4.0 MB)](demo-recording/3-chat-traceability.webm). The clip (2 min) follows a chat call that hits a refund limit and is offered to a person, then reads it back in the console. It is a recording of a run, not a script in the repo. To place a call yourself, run `scripts/smoke_call` ([setup first](docs/1-start-cloud.md)).

## Results

| Result | Value | Command |
|---|---|---|
| Red-team attack cases | 23 | `ls redteam/attacks/*.json \| wc -l` |
| Speech to text, concurrency 1 | 0.85 s for 2.5 s of audio | `SYNAPSE_LOAD_SMOKE=1 .venv/bin/python -m pytest -m timing tests/test_load_speech.py` |
| Claude cost per test call | $0.0015 median (102 calls) | usage ledger, see [results](docs/ops/results.md) |

All rows and their limits: [results.md](docs/ops/results.md).

## Try it

Needs macOS on Apple Silicon, [Podman](https://podman.io) with a 16 GB VM, Python 3.14, uv, Node, and either Claude (`ant auth login`) or Ollama ([local guide](docs/1-start-local.md)). Do the [first-time setup](docs/1-start-cloud.md), then:

```sh
STACK_DEMO=1 STACK_MTLS=1 STUDIO_USE_ANT_LOGIN=1 scripts/stack.sh up --test
scripts/smoke_call --check
scripts/smoke_call
```

`--check` places no call. It exits 2 if the stack is not up and healthy, and `--dry-run` exits 3 after listing its steps.

## Architecture

![Synapse architecture: callers, guardrails, agents, tools, knowledge grounding, safety, observability and explainability](docs/diagrams/platform-architecture.svg)

- call-state approves every handoff and checks every tool action against policy.
- Guardrails treat caller words as untrusted text on the way in, and check each sentence before it is spoken.
- Observer agents and staff watch the same call and can step in.

More: [how to read the diagram](docs/architecture.md#how-to-read-the-readme-diagram), [architecture views](docs/architecture.md), [technical pages](docs/tech/index.md), [interactive diagram](docs/diagrams/platform-architecture.html).

## What Synapse gives you

| Group | Feature | What you do or get |
|---|---|---|
| Build | [Agents as data](docs/tech/design.md) | Define agents, flows, policies and guardrail settings as versioned records in the console. Sign a set of them for release. |
| Build | [LangGraph flows](docs/tech/flow-execution.md) | Write a flow as a document. It compiles to a LangGraph graph that call-state runs. |
| Build | [Tools and MCP](docs/tech/call.md#tool-call-policy-tier-confirmation) | Connect tools. One typed runner gates every call. The MCP gateway is off by default. |
| Build | [Knowledge](docs/tech/ground-provider.md) | Ask outside grounding providers for evidence. Agents answer with citations or refuse. Documents are approved in the console. |
| Build | [Memory](docs/ops/memory.md) | Remember callers across calls. Erase them on request. |
| Build | [Prompt releases](docs/3-prompt-releases.md) | Pass a prompt version through a gate. A person releases or rolls back. |
| Run | [Voice pipeline](docs/ops/latency-budget.md#worker-code) | Run calls on LiveKit with speech in and out and turn detection. |
| Run | [Self-recovery](docs/ops/recovery-gate.md) | Let an incident-response agent restart one stopped service through a mutual-TLS gate. Every call is audited. |
| Run | [Handoff to a person](docs/tech/handoff-escalation.md) | Move a call to another agent or a human with a state machine. |
| Run | [Model routing](docs/2-models.md) | Map each role to a cloud or local model in `providers.toml`, with fallback. |
| Control | [Policy](docs/tech/security.md#guard-and-policy-at-a-glance) | Deny every tool action by default. Each decision names its rule. |
| Control | [Guardrails](docs/4-security-checks.md) | Screen caller text in and agent text out, with masks and per-agent settings. |
| Control | [Spend caps](docs/2-models.md) | Set budgets per scope in `providers.toml`. Read a per-call usage ledger. |
| Control | [Observers](docs/tech/observers-interventions.md) | Score each call. Turn on staff coaching, flagging or locking a call when you want them. |
| Observe | [Observability](docs/tech/tracing.md) | Read one Langfuse trace per call with per-turn stage times. Grafana metrics are opt-in. |
| Observe | [Call story](docs/tech/tracing.md) | Read a call's evidence as a story, and ask the explain view why. |
| Prove | [Red team](redteam/attacks) | Run 23 attack cases, graded on stored state. |
| Prove | [Offline promptfoo](docs/ops/promptfoo-offline.md) | Run promptfoo attacks against the agent with no data leaving the machine. Built and reviewed, not yet run. |
| Prove | [Evals and gate](docs/4-testing.md) | Gate a version on search, answer and judge checks. A judge outage is never a pass. |
| Prove | [Prompt improvement](docs/3-prompt-releases.md) | Search for better prompts offline, or with the studio loop. Both propose candidates and activate nothing. |

Where each feature lives in the code: [module map](docs/ref-module-map.md).

## Knowledge providers

A provider is a service that returns evidence for a question. Synapse asks providers through one contract, `POST /v1/ground`. Three providers implement it, and only citetrail answers calls today.

A separate test harness ran all three on the same 34 documents: 236 questions, 120 unanswerable and 116 answerable, one read-only pass. A false answer is an answer to an unanswerable question.

| | citetrail | citemind | citesearch |
|---|---|---|---|
| False answers (of 120) | 8 to 11 | 33 | 2 |
| Correct (of 116) | 92 to 95 | 83 | 25 |
| Median latency, provider alone | about 2.1 s | 12 ms | 59 ms |
| Past-period correct (of 9) | 8 | 1 | 0 (declines unless the request sends `as_of` or `include_superseded`) |
| Uses a model | yes | no | no |
| Contract version | 0.6 | 0.6 | 0.6 |

citetrail answers best. citemind is fast but wrong about 3 times as often. citesearch almost never gives a false answer but declines 78% of answerable questions.

Route options:

- **citetrail only (shipped).** An outage plays the "search is down" line. No extra false answers.
- **All three chained.** Not recommended: a fallback's false answers reach callers.
- **citetrail plus one fallback.** Not built. A test with citetrail forced down found a small gain: 24 to 28 more answers of 116 during an outage.

In that test Synapse kept a fallback answer only when the provider said it was confident and the evidence came from an approved document. Every other answer became the "search is down" line.

| Fallback | Answerable questions answered (of 116) | False answers (of 120) | Searches that became "search is down" (of 236) |
|---|---|---|---|
| citemind | 28 | 1 | 206 |
| citesearch | 24 | 2 | 209 |

Details: [grounding providers](docs/tech/ground-provider.md).

## Built with

| Job | Tool | What it does in Synapse |
|---|---|---|
| Agent flows | [LangGraph](https://docs.langchain.com/oss/python/langgraph/overview) | Each flow is a graph, compiled and checked before it ships; interrupts pause for a person |
| Real-time voice | [LiveKit Agents](https://docs.livekit.io/agents/) | Runs the agents inside live calls over WebRTC |
| Tool access | [MCP](https://modelcontextprotocol.io/specification/latest) | One gateway between agents and the apps they use |
| Models | [Claude](https://platform.claude.com/docs), [Ollama](https://docs.ollama.com/) | A model per role, in the cloud or on your machine |
| Memory | [Mem0](https://docs.mem0.ai/) on [Qdrant](https://qdrant.tech/documentation/), [BGE](https://huggingface.co/BAAI/bge-small-en-v1.5) embeddings | Remembers callers across calls, with erasure |
| Knowledge | Grounding providers over `POST /v1/ground` and mutual TLS | Evidence for answers that cite or refuse. Synapse keeps no search index |
| Tracing and evals | [Langfuse](https://langfuse.com/docs/observability/overview), [OpenTelemetry](https://opentelemetry.io/docs/) | One trace per call across every service, plus eval scores |
| Speech | [Whisper](https://arxiv.org/abs/2212.04356), [Kokoro](https://huggingface.co/hexgrad/Kokoro-82M), [Silero VAD](https://github.com/snakers4/silero-vad), [WeSpeaker](https://arxiv.org/abs/2210.17016) | Hears the caller, speaks back, detects turns, checks voiceprints |

## Known gaps

- Runs only on macOS with Podman on Apple Silicon. The GitHub `ci` workflow is disabled, so run `scripts/ci_local.sh`.
- No SSO, and a release needs no second approver.
- The bank tools are built into call-state rather than behind MCP.
- Speech and cost rows come from [capacity.md](docs/ops/capacity.md) and were not re-run. No concurrent-call ramp has run.
- `promote` and `regate` record eval results you supply. They do not run the evals.
- Chat sessions live in memory.

## Docs

- [All guides](docs/README.md)
- [One call, start to finish](docs/ref-call-path.md#one-call-start-to-finish), [architecture views](docs/architecture.md), [technical pages](docs/tech/index.md)
- [Human in the loop](docs/3-human-in-the-loop.md), [module map](docs/ref-module-map.md), [observability](docs/ops/observability.md)
- [Further reading](docs/ref-further-reading.md), [QUIC mode](docs/ref-quic-mode.md)

## License

Apache-2.0, see [LICENSE](LICENSE). Third-party code and models keep their own licences: [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md), [model attributions](docs/ref-model-attributions.md).
