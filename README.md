# Synapse

**Voice and chat agents you build as data, run on LiveKit, and can trace, explain and hand to a person.**

Synapse is a platform for multi-agent voice and chat calls that runs on one Mac. You build agents, tools, policies and flows in a studio, then release them through gates without code changes. Every call leaves a trace, a story and a reason for each routing decision.

It exists to show how a multi-agent voice system can be safe, observable and explainable end to end. A sample bank is the scenario: the agents and flows are data, but the bank tools are code.

## Quick start

Full steps: [cloud profile (Claude)](docs/1-start-cloud.md) or [local profile (Ollama)](docs/1-start-local.md). In outline (the full doc adds `ant auth login`, the Podman machine and seed steps before the smoke call):

```sh
STACK_DEMO=1 scripts/setup.sh                                      # venvs, models, images
scripts/synapse init && scripts/synapse trust-ca --yes             # local CA, certs, secrets
scripts/seed knowledge && scripts/preflight                        # corpus, checks
STACK_DEMO=1 STACK_MTLS=1 STUDIO_USE_ANT_LOGIN=1 scripts/stack.sh up --test   # or SYNAPSE_MODEL_PROFILE=local
scripts/smoke_call                                                 # one call end to end (needs up --test)
```

Needs macOS, Homebrew, Podman (16 GB VM), Python 3.14, uv, Node and the `ant` CLI (cloud profile). See [Status](#status) before you try it. Every other guide is indexed in [docs/README.md](docs/README.md).

## At a glance

| Area | What you get | Where |
|---|---|---|
| Agents as data | Versioned agents, tools, policies, flows; draft, publish, gate, test, live | `synapse/studio/` |
| Flows | Declared call flows; call-state decides each move, LangGraph checks it | `synapse/flow/`, `synapse/workers/flow_langgraph.py` |
| Real-time calls | LiveKit agent worker, WebRTC or QUIC caller leg, chat on the same agents | `synapse/workers/agent.py`, `synapse/customer/` |
| Observability | Langfuse session per call, opt-in OpenTelemetry, live wall, call story | `synapse/tracing.py`, `synapse/otel.py`, `synapse/callstate/story.py` |
| Explainability | Per-call "why" view, release evidence per prompt version | `synapse/console/explain_api.py` |
| Red teaming | 23 attacks graded on stored state, held-out sets, release gates | `redteam/`, `synapse/redteam/`, `synapse/evals/` |
| Safety | Guard masking, caller-data policy, default-deny policy, people in the loop, model gating, spend caps | `synapse/guard/`, `synapse/policy/`, `synapse/escalation/` |
| Memory and RAG | Caller memory with retention and erasure; local hybrid search with citations | `synapse/memory/`, `synapse/knowledge/` |
| Models | Each role on Claude or local Ollama by config (builder is cloud-only) | `deploy/providers.toml`, `deploy/providers.local.toml` |
| Security | mTLS with a local CA, file secrets, allow-list egress, hardened containers | `synapse/pki/`, `synapse/tls/`, `synapse/egress/` |

## Architecture

One compose stack ([`deploy/compose.yaml`](deploy/compose.yaml)) plus opt-in overlays chosen by `STACK_*` flags in `scripts/stack.sh`. Whisper speech-to-text runs on the host.

```mermaid
flowchart LR
  caller["Caller browser"] --> callstate["call-state :8800"]
  caller --> livekit["LiveKit"]
  caller -. "demo" .-> customer["customer page :8901"]
  customer --> callstate
  staff["Staff browser"] --> console["console :8900"]
  console --> callstate
  console --> studio["studio (profile)"]
  callstate -- "dispatch" --> livekit
  callstate -. "reads published bundle" .-> studio
  livekit <--> agent["agent worker x2"]
  agent --> callstate
  agent --> memory["memory"]
  agent --> knowledge["knowledge / RAG"]
  agent --> tts["Kokoro TTS"]
  agent --> stt["Whisper STT (host)"]
  agent --> llm["LLM: Claude or Ollama"]
  agent -. "STACK_MCP" .-> mcp["MCP gateway"]
  observer["observers"] --> callstate
  observer --> llm
  agent --> langfuse["Langfuse"]
  callstate --> langfuse
```

| Service | Role |
|---|---|
| `callstate` | Source of truth for calls: record, masked transcript, flow position, policy, escalation, call page |
| `agent` | LiveKit worker: VAD, turn detection, STT, LLM, TTS, tools, handoffs |
| `console` | Staff gateway and React app: desk, wall, approvals, studio, prompts, audit, erasure, cost |
| `memory`, `knowledge` | Caller memory and retrieval services |
| `observer` | Observers and supervisor off the reply path |
| `studio`, `studio-assistant` | Agent studio and a builder assistant that only proposes drafts |
| `langfuse-*` | Six containers for tracing |
| Overlays | `demo`, `mtls`, `quic`, `local-models`, `mcp-apps`, `otel`, `callstate-pg`, `console-tls` |

## One call's path

```mermaid
sequenceDiagram
  participant B as Browser
  participant C as call-state
  participant L as LiveKit
  participant A as Agent worker
  participant M as LLM
  B->>C: POST /calls (pins flow and agent versions)
  C->>L: create_dispatch(agent)
  B->>L: join room (WebRTC, or MoQ over QUIC)
  L->>A: rtc_session
  A->>C: flow event
  C-->>A: next position (agent, fixed line)
  B->>A: speech, VAD, Whisper STT
  A->>M: guarded, quoted input
  M-->>A: reply or tool call
  A->>C: tool action (policy, tier, confirm)
  A->>B: sentence-checked reply, Kokoro TTS
  A->>C: masked transcript
  Note over A,C: handoff: model asks, call-state decides, next agent commits
  Note over C: after hang-up: memory extract, reviewer, usage, call story
```

## How it works

### Agents as data

Agents, tools, guardrails, policies, caller-data policies, templates, flows and bindings are versioned blocks in [`synapse/studio/`](synapse/studio/). A version is immutable and hashed, and every lifecycle step writes an audit row first. Call-state reads an HMAC-signed published bundle, and each flow pins the agent versions it runs.

A builder assistant ([`synapse/studio/assistant/`](synapse/studio/assistant/)) proposes drafts from chat. An admin accepts each change, and nothing goes live from chat. Built-in tools stay in code ([`catalogue.py`](synapse/studio/catalogue.py)); new behaviour comes from studio agents, flows and http, sql or mcp tools.

### Flows and LangGraph

A flow is a strict YAML document with say, collect, agent, confirm, review, action, end, escalate and call steps ([`synapse/flow/model.py`](synapse/flow/model.py)). Call-state's position machine ([`machine.py`](synapse/flow/machine.py)) decides every move.

The worker compiles the same document into a LangGraph `StateGraph` ([`flow_graph.py`](synapse/workers/flow_graph.py)) and replays each move. On a disagreement it holds the call and adopts call-state's position. `FLOW_ENGINE=direct` drops the graph, and `FLOW_EXEC=graph` (off by default, needs Postgres) runs LangGraph inside call-state with a checkpointer.

A handoff is three steps: the model asks with `transfer`, call-state checks the hop limit and target, and the next agent's `on_enter` commits. Code, not the model, builds the next agent's context ([`handoff.py`](synapse/workers/handoff.py)).

### Real-time voice and chat

Call-state dispatches one LiveKit worker session per call ([`agent.py`](synapse/workers/agent.py)). The pipeline is Silero VAD, the LiveKit turn detector, Whisper on the host and Kokoro in a container. All speech stays local, and the worker refuses remote LiveKit hosts.

Calls run over WebRTC on stock LiveKit by default. QUIC mode is an opt-in (`STACK_QUIC=1`, needs mTLS and three forks): the browser reaches LiveKit over Media over QUIC on WebTransport, and LiveKit bridges to the WebRTC worker ([`docs/ref-quic-mode.md`](docs/ref-quic-mode.md)).

Chat uses the same agents: text reaches the worker by long-poll, and a chat can add a voice leg on the same call id.

### Observability

[`synapse/tracing.py`](synapse/tracing.py) exports OTLP spans to Langfuse with `langfuse.session.id` set to the call id, so one call is one Langfuse session. Values are masked, and observer readings become Langfuse scores.

OpenTelemetry for operators is opt-in ([`synapse/otel.py`](synapse/otel.py), `STACK_OTEL=1`) and drops any attribute not on an allow-list. The console wall streams live calls over server-sent events. `scripts/call_story.sh CALL_ID` tells one call from ring to post-call and lists missing stages ([`story.py`](synapse/callstate/story.py)).

### Explainability

`GET /api/calls/{id}/explain` ([`explain_api.py`](synapse/console/explain_api.py)) joins call detail, decision rows, the worker audit trail and the cost ledger. Decision rows record checks, handoffs, guard locks, card actions and the prompt and flow pin. So each route on a call has a recorded reason.

The Prompts screen shows release evidence per version: calls, refusals, handoffs, example calls, scorecards, gate result, tokens and lineage ([`docs/3-prompt-releases.md`](docs/3-prompt-releases.md)). The audit log is an HMAC hash chain of typed rows, checked by `scripts/audit_verify.py`.

### Red teaming and release gates

[`redteam/attacks/`](redteam/attacks/) holds 23 attacks (data, manipulation and safety) with canaries, an expected defence and pass rules. [`synapse/redteam/forced.py`](synapse/redteam/forced.py) plays a fully tricked model against the real call-state, and [`grade.py`](synapse/redteam/grade.py) grades stored state, never wording. These attacks run in pytest; live-model red teaming comes from each agent's and prompt's own red-team sets.

A studio agent passes its gate only if every scenario passes 3 runs out of 3 ([`agent_eval.py`](synapse/studio/agent_eval.py)). An agent that handles personal data needs red-team scenarios. Prompt releases check frozen sections, prompt checks and token growth ([`synapse/evals/gate.py`](synapse/evals/gate.py)). The operator runs the held-out and red-team sets, which are pinned by digest, and the gate records the result.

An improvement loop ([`synapse/loop/`](synapse/loop/)) stops at candidate, and a person promotes.

### Safety controls

| Control | How | Where |
|---|---|---|
| Guard | Quotes and screens untrusted text, masks PINs and ids, blocks topics; a profile can only add controls | `synapse/guard/` |
| Caller-data policy | Studio sensitivity block over a code baseline no policy can loosen | `synapse/guard/sensitivity_baseline.py` |
| Output check | Replies held to a sentence end and checked one sentence at a time | `synapse/workers/output.py` |
| Policy | One `authorize` call, default deny, rules as data; studio policies can only narrow | `synapse/policy/` |
| Prompt injection | Locks the call; no bank tool runs after that | `POST /calls/{id}/guard_flag` |
| People in the loop | Desk offer, hold window, review step for actions, listen-in, whisper, take-over | `synapse/escalation/`, [`docs/3-human-in-the-loop.md`](docs/3-human-in-the-loop.md) |
| Errors go to people | A model fault queues the caller for a person instead of ending the call | `synapse/workers/human.py` |
| Model gating | A prompt approved on one model is not active on another until it is re-gated | `synapse/providers/gating.py` |
| Spend caps | Per-call budget and durable budgets; a voice turn is never refused for money | `synapse/usage.py`, `synapse/usage_store.py` |
| Staff auth | scrypt, server-side sessions, CSRF, lockout, step-up per request, role table | `synapse/console/` |

### Memory

The memory service ([`synapse/memory/`](synapse/memory/)) keeps transcripts and episodes in SQLite and facts in Mem0 on local Qdrant. Mem0's own LLM is replaced: one model call extracts facts from the masked transcript after the call, and embeddings come from local bge. Facts expire 90 days after the last write, with 50 per caller, and erasure deletes every layer and leaves a tombstone ([`docs/ops/memory.md`](docs/ops/memory.md)).

### Knowledge and RAG

[`synapse/knowledge/`](synapse/knowledge/) combines SQLite FTS5 and cosine search over bge-small-en-v1.5 embeddings run with ONNX on CPU. A refusal gate drops weak matches, answers carry numbered citations, and the code checks each spoken sentence against the sources. Uploads wait in quarantine until an admin approves them, and every answer is logged for human review.

### Models: cloud and local

[`deploy/providers.toml`](deploy/providers.toml) binds each role (voice, observer, supervisor, judge, builder, memory extract and more) to Claude. `SYNAPSE_MODEL_PROFILE=local` switches to [`providers.local.toml`](deploy/providers.local.toml) with Ollama models and refuses any off-machine entry, with no fallback. Prompt caching breakpoints are set per role ([`factory.py`](synapse/providers/factory.py)).

The local profile degrades: the builder role is refused, and the Ollama hop is plain HTTP with no auth ([`docs/2-models.md`](docs/2-models.md)).

### Security

[`synapse/pki/`](synapse/pki/) runs a name-constrained local root CA. Leaf certificates last 24 hours by default and carry SPIFFE-style identities checked per route ([`synapse/tls/`](synapse/tls/)). Secrets are mode-600 files mounted at `/run/secrets` and never printed ([`docs/2-certs-and-secrets.md`](docs/2-certs-and-secrets.md)).

App containers run read-only with all capabilities dropped. Connectors and the local model relay go through a default-deny allow-list proxy ([`synapse/egress/`](synapse/egress/)). On the cloud profile, model callers sit on an open egress network.

### MCP

Under `STACK_MCP=1` an MCP server ([`synapse/mcpserver/`](synapse/mcpserver/)) is the one gateway from agents to demo apps and third-party MCP servers. Call-state decides each tool call, and the server runs only what the call pinned, with argument checks, rate limits and declared fields only.

## Status

Built and tested on one machine: about 25,000 Python tests, about 2,000 web tests and a Playwright suite that places 35 calls ([`docs/4-testing.md`](docs/4-testing.md)). Not built or limited:

- **QUIC mode needs forks.** The default stack runs stock LiveKit and the stock `livekit-client`, no forks. The opt-in QUIC mode needs three forks, which must be public before anyone else can use it ([`docs/ref-quic-mode.md`](docs/ref-quic-mode.md)).
- **Platform.** macOS and Podman only; Apple Silicon is assumed (Whisper runs on MLX). No Docker or Linux docs. CI runs only the setup-doc check and the smoke test tier, and only by hand: verify locally with `scripts/test_fast.sh`, `scripts/check_docs_commands.sh` or `scripts/ci_local.sh` (the CI steps in a throwaway Linux container).
- **No SSO.** Staff log in with local passwords. Releases need no second approver.
- **Not seedable yet.** Studio agents and flows, caller-data policy, tools, guardrails, policies, templates and retrieval settings are built by hand ([`docs/3-build-by-hand.md`](docs/3-build-by-hand.md)). A reset script releases the sample agents through the real gates.
- **Gates.** Prompt `promote` and `regate` record the held-out and red-team results you pass in; they do not run the sets. The `request_human` branch is tested only by live calls.
- **QUIC.** Opt in. Caller leg only, mTLS only, tested in Chrome only. Its certificate is renewed by hand.
- **Scale.** Customer chat sessions, the knowledge index and Qdrant live in memory. The `/cost` page shows live calls only.
- **Cloud login.** The cloud profile uses `ant auth login`; an API key file is the alternative ([`docs/2-models.md`](docs/2-models.md)).

## Repository layout

| Path | Contents |
|---|---|
| `synapse/` | Python services, workers, studio, guard, policy, evals |
| `synapse/console/web/` | React console and customer page |
| `deploy/` | Compose files, overlays, provider configs, image manifest |
| `flows/`, `prompts/` | File-based flows and versioned prompts with checks, held-out and red-team sets |
| `redteam/` | Attacks, payloads and templates |
| `seed/` | Sample bank: customers, knowledge, studio agents, lines |
| `tests/`, `e2e/` | pytest suites and Playwright call tests |
| `docs/` | Setup, operations and reference ([index](docs/README.md)) |

## Concepts and references

| Concept | One line | Source |
|---|---|---|
| LangGraph | Library for stateful agent graphs with checkpoints | [docs](https://docs.langchain.com/oss/python/langgraph/overview) |
| Interrupts | LangGraph pauses a graph to wait for input or a person | [docs](https://docs.langchain.com/oss/python/langgraph/interrupts) |
| LiveKit Agents | Framework for real-time agents that join media rooms | [docs](https://docs.livekit.io/agents/) |
| WebRTC | Browser standard for real-time audio and video | [W3C](https://www.w3.org/TR/webrtc/) |
| QUIC | UDP transport with built-in TLS and streams | [RFC 9000](https://www.rfc-editor.org/rfc/rfc9000) |
| WebTransport | Browser API for QUIC streams and datagrams | [W3C](https://www.w3.org/TR/webtransport/) |
| Media over QUIC | IETF draft for media delivery over QUIC | [IETF draft](https://datatracker.ietf.org/doc/draft-ietf-moq-transport/) |
| Model Context Protocol | Standard protocol for models to call tools and data | [spec](https://modelcontextprotocol.io/specification/latest) |
| OpenTelemetry | Vendor-neutral traces, metrics and logs | [docs](https://opentelemetry.io/docs/) |
| GenAI semantic conventions | OpenTelemetry attribute names for model calls | [repo](https://github.com/open-telemetry/semantic-conventions-genai) |
| Langfuse | Open source tracing and evals for LLM apps | [docs](https://langfuse.com/docs/observability/overview) |
| Server-sent events | One-way HTTP event stream from server to browser | [WHATWG](https://html.spec.whatwg.org/multipage/server-sent-events.html) |
| Retrieval-augmented generation | Ground model answers in retrieved documents | [Lewis et al. 2020](https://arxiv.org/abs/2005.11401) |
| BGE embeddings | Small English text embedding model | [model card](https://huggingface.co/BAAI/bge-small-en-v1.5) |
| Mem0 | Memory layer that stores facts for agents | [docs](https://docs.mem0.ai/) |
| Qdrant | Vector database, used here in local mode | [docs](https://qdrant.tech/documentation/) |
| Whisper | Speech recognition model | [paper](https://arxiv.org/abs/2212.04356) |
| Kokoro | Small text-to-speech model | [model card](https://huggingface.co/hexgrad/Kokoro-82M) |
| Silero VAD | Voice activity detector | [repo](https://github.com/snakers4/silero-vad) |
| WeSpeaker | Speaker embedding toolkit, used for voiceprints | [paper](https://arxiv.org/abs/2210.17016) |
| Ollama | Runs open-weight models on a local machine | [docs](https://docs.ollama.com/) |
| Prompt caching | Reuse a cached prompt prefix across calls | [Claude docs](https://platform.claude.com/docs/en/build-with-claude/prompt-caching) |
| OWASP LLM Top 10 | Common security risks in LLM apps, such as prompt injection | [OWASP](https://genai.owasp.org/llm-top-10/) |
| NIST AI RMF | Framework to govern, map, measure and manage AI risk | [NIST AI 100-1](https://www.nist.gov/publications/artificial-intelligence-risk-management-framework-ai-rmf-10) |
| NIST GenAI profile | AI RMF profile for generative AI risks | [NIST AI 600-1](https://doi.org/10.6028/NIST.AI.600-1) |
| Adversarial ML taxonomy | NIST terms for attacks on AI systems, the basis for red teaming | [NIST AI 100-2](https://csrc.nist.gov/pubs/ai/100/2/e2025/final) |
| mTLS | Both sides of a TLS connection prove identity with certificates | [RFC 8446](https://www.rfc-editor.org/rfc/rfc8446) |
| Compose | File format for multi-container stacks | [spec](https://compose-spec.io/) |

## License

Apache-2.0, see [LICENSE](LICENSE). Third-party code, images and models keep their own licences: see [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) and [docs/ref-model-attributions.md](docs/ref-model-attributions.md).
