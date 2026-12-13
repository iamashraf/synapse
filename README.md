# Synapse

**A multi-agent system built on agentic principles and frameworks: LangGraph, LiveKit, MCP, Langfuse and more.**

Synapse is a platform for building, releasing and running multi-agent systems on one Mac. Agents, tools, policies and flows are data. Every decision is traced and explained, and a person can take over.

The sample scenario is a bank's voice calls and customer chat. The bank is sample data: it shows the platform on a live call.

## Sample use case

A caller starts a call to a bank. A front-door agent verifies them and hands off to specialists. The system masks personal data, checks policy before each action, and escalates to a person when it cannot help. See [one call's path](docs/ref-call-path.md) and [human in the loop](docs/3-human-in-the-loop.md).

## Architecture

[![Platform architecture](docs/diagrams/platform-architecture.svg)](docs/diagrams/platform-architecture.html)

Four layers: channels (browser call page, customer chat, staff console), control plane (call-state, studio, policy), agent runtime (LiveKit workers, observers, memory, knowledge) and build and release (studio, gates, red team). Open the [interactive diagram](docs/diagrams/platform-architecture.html) for detail. One compose stack ([`deploy/compose.yaml`](deploy/compose.yaml)) plus overlays chosen by `STACK_*` flags in `scripts/stack.sh`.

## What the platform does

| Capability | What | Where |
|---|---|---|
| Agents as data | Versioned, hashed agents, tools, guardrails, policies and flows; draft, publish, gate, test, live | `synapse/studio/` |
| Build by chat | An assistant proposes drafts; an admin accepts; it has no activate tool | `synapse/studio/assistant/` |
| Flows | Call-state decides each move; LangGraph compiles the flow and checks it | `synapse/flow/`, `synapse/workers/flow_graph.py` |
| Handoffs | The model asks, call-state checks hop limit and target, the next agent commits | `synapse/workers/handoff.py` |
| Guardrails and policy | Quote and mask untrusted text; default-deny policy; sentence-level output check | `synapse/guard/`, `synapse/policy/` |
| People in the loop | Desk offer, review step, listen-in, take-over; a model fault queues a person | `synapse/escalation/` |
| Memory and RAG | Caller memory with retention and erasure; local hybrid search with citations | `synapse/memory/`, `synapse/knowledge/` |
| Observability | Langfuse session per call; opt-in OpenTelemetry; call story; live wall | `synapse/tracing.py`, `synapse/callstate/story.py` |
| Explainability | A recorded reason for each route; release evidence per prompt version | `synapse/console/explain_api.py` |
| Red team and gates | 23 attacks graded on stored state; 3 of 3 eval runs to pass a gate | `redteam/`, `synapse/evals/` |
| Models per role | Each role on Claude or local Ollama by config | `deploy/providers.toml` |

## Module map

| Capability | Module | What it does | Doc |
|---|---|---|---|
| Call state | `synapse/callstate/` | Call record, masked transcript, flow position, policy | [call path](docs/ref-call-path.md) |
| Agent worker | `synapse/workers/` | LiveKit session: VAD, STT, LLM, TTS, tools, handoffs | [call path](docs/ref-call-path.md) |
| Studio | `synapse/studio/` | Versioned blocks, lifecycle, HMAC-protected bundle | [build by hand](docs/3-build-by-hand.md) |
| Prompts and loop | `prompts/`, `synapse/prompts/`, `synapse/loop/` | Versioned prompts; improvement loop stops at candidate | [prompt releases](docs/3-prompt-releases.md) |
| Evals and red team | `synapse/evals/`, `synapse/redteam/`, `synapse/sim/` | Judge, gates, forced attacks, simulated callers | [testing](docs/4-testing.md) |
| Providers | `synapse/providers/` | Roles to Claude or Ollama, caching, gating | [models](docs/2-models.md) |
| Memory | `synapse/memory/` | SQLite plus Mem0 on embedded Qdrant | [memory](docs/ops/memory.md) |
| Knowledge | `synapse/knowledge/` | FTS5 plus bge cosine, refusal gate, citations | [build by hand](docs/3-build-by-hand.md) |
| Voiceprint | `synapse/voiceprint/` | Speaker check with WeSpeaker; embeddings only | [environment](docs/2-environment-variables.md) |
| Console | `synapse/console/` | Staff gateway and React app | [console SSE](docs/ref-console-sse.md) |
| Customer page | `synapse/customer/` | Chat and call page (demo overlay only) | [build by hand](docs/3-build-by-hand.md) |
| MCP gateway | `synapse/mcpserver/` | One gateway to apps and MCP servers (`STACK_MCP=1`) | [environment](docs/2-environment-variables.md) |
| Demo apps | `synapse/crm/`, `synapse/delivery/` | Mock CRM and delivery services behind MCP | [environment](docs/2-environment-variables.md) |
| Security | `synapse/pki/`, `synapse/tls/`, `synapse/egress/` | Local CA, mTLS identities, allow-list egress proxy | [certs and secrets](docs/2-certs-and-secrets.md) |
| Setup CLI | `synapse/setup/`, `scripts/synapse` | init, doctor, rotate, trust-ca | [certs and secrets](docs/2-certs-and-secrets.md) |
| Backup | `scripts/backup.sh` | Nightly backup of the stores, with restore | [backup and restore](docs/ops/backup-restore.md) |
| Observability | `synapse/tracing.py`, `synapse/otel.py` | Langfuse over OTLP; opt-in collector | [observability](docs/ops/observability.md) |

## Quick start

Stock LiveKit over WebRTC, no forks. Full steps: [cloud profile](docs/1-start-cloud.md) or [local profile](docs/1-start-local.md). In outline (the full guide adds the Podman machine, checks, the first `stack.sh up` and the seeds before the studio steps):

```sh
STACK_DEMO=1 scripts/setup.sh
scripts/synapse init
scripts/synapse trust-ca --yes
STACK_DEMO=1 STACK_MTLS=1 STUDIO_USE_ANT_LOGIN=1 scripts/stack.sh studio
scripts/studio_reset.sh base --yes --seed-only
STACK_DEMO=1 STACK_MTLS=1 STUDIO_USE_ANT_LOGIN=1 scripts/stack.sh up --test
scripts/smoke_call
```

QUIC is an opt-in caller mode that needs three forks: see [ref-quic-mode.md](docs/ref-quic-mode.md). It needs macOS, Podman, Python 3.14, uv, Node and the `ant` CLI. All guides: [docs/README.md](docs/README.md).

## Status

Built and tested on one machine: 25,138 Python tests collected, 23 attack cases, 213 web test files, and a Playwright suite that places 35 calls ([`docs/4-testing.md`](docs/4-testing.md)). Limits:

- **Platform.** macOS, Podman and Apple Silicon only. CI is manual (`scripts/ci_local.sh`).
- **No SSO.** Staff use local passwords. Releases need no second approver.
- **Not seedable.** Beyond the sample agents (`scripts/studio_reset.sh base`), studio agents, flows, tools, policies and retrieval settings are built by hand ([`docs/3-build-by-hand.md`](docs/3-build-by-hand.md)).
- **Gates.** Prompt `promote` and `regate` record the held-out and red-team results you pass in. They do not run the sets. The red-team check for personal-data agents is off by default (`STUDIO_RED_TEAM_REQUIRED=0`).
- **Local profile.** The builder assistant is refused at runtime until its Ollama model is probed ([`docs/2-models.md`](docs/2-models.md)).
- **Scale.** Customer chat sessions and the knowledge index live in memory.
- **QUIC mode.** Needs private forks, mTLS and Chrome.

## Repository layout

| Path | Contents |
|---|---|
| `synapse/` | Python services, workers, studio, guard, policy, evals |
| `deploy/` | Compose files, overlays, provider configs, image manifest |
| `flows/`, `prompts/` | File-based flows and versioned prompts |
| `redteam/` | Attacks, payloads and templates |
| `seed/` | Sample bank data |
| `tests/`, `e2e/` | pytest suites and Playwright call tests |
| `docs/` | Setup, operations and reference ([index](docs/README.md)) |

## Concepts and references

| Concept | One line | Source |
|---|---|---|
| LangGraph | Library for stateful agent graphs with checkpoints | [docs](https://docs.langchain.com/oss/python/langgraph/overview) |
| Interrupts | LangGraph pauses a graph to wait for input or a person | [docs](https://docs.langchain.com/oss/python/langgraph/interrupts) |
| Model Context Protocol | Standard protocol for models to call tools and data | [spec](https://modelcontextprotocol.io/specification/latest) |
| OpenTelemetry | Vendor-neutral traces, metrics and logs | [docs](https://opentelemetry.io/docs/) |
| GenAI semantic conventions | OpenTelemetry attribute names for model calls | [repo](https://github.com/open-telemetry/semantic-conventions-genai) |
| Langfuse | Open source tracing and evals for LLM apps | [docs](https://langfuse.com/docs/observability/overview) |
| Retrieval-augmented generation | Ground model answers in retrieved documents | [Lewis et al. 2020](https://arxiv.org/abs/2005.11401) |
| BGE embeddings | Small English text embedding model | [model card](https://huggingface.co/BAAI/bge-small-en-v1.5) |
| Mem0 | Memory layer that stores facts for agents | [docs](https://docs.mem0.ai/) |
| Qdrant | Vector database, used here in local mode | [docs](https://qdrant.tech/documentation/) |
| Prompt caching | Reuse a cached prompt prefix across calls | [Claude docs](https://platform.claude.com/docs/en/build-with-claude/prompt-caching) |
| Ollama | Runs open-weight models on a local machine | [docs](https://docs.ollama.com/) |
| OWASP LLM Top 10 | Common security risks in LLM apps, such as prompt injection | [OWASP](https://genai.owasp.org/llm-top-10/) |
| NIST AI RMF | Framework to govern, map, measure and manage AI risk | [NIST AI 100-1](https://www.nist.gov/publications/artificial-intelligence-risk-management-framework-ai-rmf-10) |
| NIST GenAI profile | AI RMF profile for generative AI risks | [NIST AI 600-1](https://doi.org/10.6028/NIST.AI.600-1) |
| Adversarial ML taxonomy | NIST terms for attacks on AI systems, the basis for red teaming | [NIST AI 100-2](https://csrc.nist.gov/pubs/ai/100/2/e2025/final) |
| mTLS | Both sides of a TLS connection prove identity with certificates | [RFC 8446](https://www.rfc-editor.org/rfc/rfc8446) |
| Compose | File format for multi-container stacks | [spec](https://compose-spec.io/) |
| LiveKit Agents | Framework for real-time agents that join media rooms | [docs](https://docs.livekit.io/agents/) |
| WebRTC | Browser standard for real-time audio and video | [W3C](https://www.w3.org/TR/webrtc/) |
| QUIC | UDP transport with built-in TLS and streams | [RFC 9000](https://www.rfc-editor.org/rfc/rfc9000) |
| WebTransport | Browser API for QUIC streams and datagrams | [W3C](https://www.w3.org/TR/webtransport/) |
| Media over QUIC | IETF draft for media delivery over QUIC | [IETF draft](https://datatracker.ietf.org/doc/draft-ietf-moq-transport/) |
| Whisper | Speech recognition model | [paper](https://arxiv.org/abs/2212.04356) |
| Kokoro | Small text-to-speech model | [model card](https://huggingface.co/hexgrad/Kokoro-82M) |
| Silero VAD | Voice activity detector | [repo](https://github.com/snakers4/silero-vad) |
| WeSpeaker | Speaker embedding toolkit, used for voiceprints | [paper](https://arxiv.org/abs/2210.17016) |

## License

Apache-2.0, see [LICENSE](LICENSE). Third-party code, images and models keep their own licences: see [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) and [docs/ref-model-attributions.md](docs/ref-model-attributions.md).
