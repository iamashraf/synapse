# Synapse

Multi-agent voice and chat with deterministic LangGraph flows on LiveKit, with guardrails, evals and traces.

You write each conversation as a flow document. Synapse turns it into a LangGraph graph, so every handoff and tool call follows a path you can read in advance and replay afterwards. Agents, tools and policies are data you change at runtime, not code. A bank contact center is the sample use case, and you can replace it.

## Why

- **Handoffs:** the model asks, call-state (the service that owns each call's record) decides.
- **Who watches:** observer agents score every live call, and staff can step in.
- **What is allowed:** tool actions are denied unless policy permits them.
- **What happened:** one trace per call, and a call story you can read back.

## See it

[![Chat call over the limit, traced in the console](docs/assets/demo-3-chat-traceability.gif)](demo-recording/3-chat-traceability.webm)

A 2 minute chat call hits a refund limit and is offered to a person, then is read back in the console ([full recording, 4.0 MB](demo-recording/3-chat-traceability.webm)). To place a call yourself, run `scripts/smoke_call` ([setup first](docs/1-start-cloud.md)).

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

More: [how to read the diagram](docs/architecture.md#how-to-read-the-readme-diagram), [interactive diagram](docs/diagrams/platform-architecture.html).

## Features

- **Build:** [agents, flows and policies as signed, versioned data](docs/tech/design.md); [LangGraph flows](docs/tech/flow-execution.md) that call-state runs; [tools behind one typed runner](docs/tech/call.md#tool-call-policy-tier-confirmation), with an MCP gateway that is off by default.
- **Knowledge and memory:** [cited answers or a refusal](docs/tech/ground-provider.md) from outside providers, and [caller memory](docs/ops/memory.md) with erasure on request.
- **Voice:** [calls on LiveKit](docs/ops/latency-budget.md#worker-code) with speech in and out and turn detection, and [handoff to another agent or a person](docs/tech/handoff-escalation.md).
- **Models and cost:** [a cloud or local model per role](docs/2-models.md) in `providers.toml`, with fallback, spend caps and a per-call usage ledger.
- **Policy and guardrails:** [deny by default](docs/tech/security.md#guard-and-policy-at-a-glance), with each decision naming its rule, and [screening of caller and agent text](docs/4-security-checks.md).
- **Observers:** [a score for each call](docs/tech/observers-interventions.md), with optional staff coaching, flagging or locking.
- **Traces:** [one Langfuse trace per call](docs/tech/tracing.md) with stage times, a readable call story and an explain view. Grafana metrics are opt-in.
- **Release and proof:** [prompt releases through a gate](docs/3-prompt-releases.md), [evals](docs/4-testing.md) where a judge outage is never a pass, [23 red-team cases](redteam/attacks), [offline promptfoo](docs/ops/promptfoo-offline.md) (built, not yet run), and [self-recovery](docs/ops/recovery-gate.md) of one stopped service through a mutual-TLS gate.

Measured numbers: [results](docs/ops/results.md).

## Knowledge providers

A provider is a service that returns evidence for a question, through one contract, `POST /v1/ground`. Three providers implement it, and only citetrail answers calls today. A test harness ([citelab](https://github.com/iamashraf/citelab)) ran all three on the same 34 documents, with 236 questions (120 unanswerable, 116 answerable). A false answer is an answer to an unanswerable question.

| | [citetrail](https://github.com/iamashraf/citetrail) | [citemind](https://github.com/iamashraf/citemind) | [citesearch](https://github.com/iamashraf/citesearch) |
|---|---|---|---|
| False answers (of 120) | 8 to 11 | 33 | 2 |
| Correct (of 116) | 92 to 95 | 83 | 25 |
| Median latency, provider alone | about 2.1 s | 12 ms | 59 ms |

citetrail answers best. The route options and the fallback test are in [grounding providers](docs/tech/ground-provider.md#what-the-three-providers-measured).

## Built with

[LangGraph](https://docs.langchain.com/oss/python/langgraph/overview), [LiveKit Agents](https://docs.livekit.io/agents/), [MCP](https://modelcontextprotocol.io/specification/latest), [Claude](https://platform.claude.com/docs), [Ollama](https://docs.ollama.com/), [Mem0](https://docs.mem0.ai/), [Qdrant](https://qdrant.tech/documentation/), [Langfuse](https://langfuse.com/docs/observability/overview), [OpenTelemetry](https://opentelemetry.io/docs/), [Whisper](https://arxiv.org/abs/2212.04356), [Kokoro](https://huggingface.co/hexgrad/Kokoro-82M), [Silero VAD](https://github.com/snakers4/silero-vad), [WeSpeaker](https://arxiv.org/abs/2210.17016).

## Known gaps

- Runs only on macOS with Podman on Apple Silicon. The GitHub `ci` workflow is disabled, so run `scripts/ci_local.sh`.
- No SSO, and a release needs no second approver.
- The bank tools are built into call-state rather than behind MCP.
- Speech and cost rows come from [capacity.md](docs/ops/capacity.md) and were not re-run. No concurrent-call ramp has run.
- `promote` and `regate` record eval results you supply. They do not run the evals.
- Chat sessions live in memory.

## Docs

- [All guides](docs/README.md), [one call, start to finish](docs/ref-call-path.md#one-call-start-to-finish), [architecture views](docs/architecture.md), [technical pages](docs/tech/index.md)
- [Human in the loop](docs/3-human-in-the-loop.md), [module map](docs/ref-module-map.md), [observability](docs/ops/observability.md), [further reading](docs/ref-further-reading.md), [QUIC mode](docs/ref-quic-mode.md)
- [Contributing](CONTRIBUTING.md), [security policy](SECURITY.md)

## License

Apache-2.0, see [LICENSE](LICENSE). Third-party code and models keep their own licences: [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md), [model attributions](docs/ref-model-attributions.md).
