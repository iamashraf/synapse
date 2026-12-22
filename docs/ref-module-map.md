# Module map

Where each capability lives in the code, and the doc that explains it. Back to the [README](../README.md).

Synapse is several services plus versioned studio data, so it has no one folder per concern. This page maps the usual production-agent concerns to the folders that hold them. The module table below lists each folder in detail.

## Concerns to folders

```text
orchestrator  synapse/callstate/ synapse/workers/ synapse/flow/ synapse/control/   runs the call and its flow
state         synapse/callstate/                                                   checkpoints, call record
prompts       prompts/ synapse/prompts/                                            versioned, gated
providers     synapse/providers/ deploy/providers.toml                             models per agent
tools         synapse/tools/ synapse/mcpserver/ synapse/studio/blocks/tool.py     typed, gated runner
search        synapse/knowledge/                                                   grounding providers, citations
memory        synapse/memory/                                                      long-term, erasable
validation    synapse/guard/ synapse/redteam/ synapse/studio/blocks/guardrail.py   checks every sentence
permissions   synapse/policy/ synapse/console/authz.py synapse/pki/ synapse/egress/   default deny
tracing       synapse/tracing.py synapse/audit/ Langfuse                           one trace per call
tests         tests/ e2e/
evals         synapse/evals/ synapse/sim/ synapse/redteam/ redteam/
config        synapse/envcfg.py deploy/providers.toml deploy/manifest.toml
deploy        deploy/ scripts/stack.sh
```

## Why not one folder per concern

- Agents, flows, policies and guardrails are versioned studio data, not code folders.
- The call checkpoint shares a transaction with the call record, so state stays inside `synapse/callstate/`.

## Module table

| Capability | Module | What it does | Doc |
|---|---|---|---|
| Call state | `synapse/callstate/` (`graphhost.py`, `story.py`, `explain.py`) | Call record, masked transcript, flow position, policy | [call path](ref-call-path.md) |
| Agent worker | `synapse/workers/` (`agent.py`, `flow_graph.py`, `turn_trace.py`) | LiveKit session: VAD, STT, LLM, TTS, tools, handoffs | [call path](ref-call-path.md) |
| Studio | `synapse/studio/` | Versioned blocks, lifecycle, HMAC-protected bundle | [build by hand](3-build-by-hand.md) |
| Prompts and loop | `prompts/`, `synapse/prompts/`, `synapse/loop/`, `synapse/evals/promote.py`, `synapse/evals/gepa.py` | Versioned prompts; improvement loop stops at candidate | [prompt releases](3-prompt-releases.md) |
| Evals and red team | `synapse/evals/`, `scripts/eval_gate.py`, `synapse/redteam/`, `redteam/attacks/`, `synapse/sim/` | Judge, gates, forced attacks, simulated callers | [testing](4-testing.md) |
| Offline promptfoo | `synapse/redteam/promptfoo_shim.py`, `redteam/promptfoo/`, `deploy/compose.promptfoo.yaml`, `scripts/promptfoo_offline.sh` | Dev-only red team on a local model, outside the gate | [promptfoo offline](ops/promptfoo-offline.md) |
| Providers | `synapse/providers/`, `synapse/usage.py` | Roles to Claude or Ollama, caching, gating | [models](2-models.md) |
| Handoff to a person | `synapse/escalation/` | State machine that moves a call to an agent or a human | [handoff](tech/handoff-escalation.md) |
| Memory | `synapse/memory/` | SQLite plus Mem0 on embedded Qdrant | [memory](ops/memory.md) |
| Knowledge | `synapse/knowledge/` | Grounding provider layer, refusal gate, citations, answer log, Documents | [ground-provider](tech/ground-provider.md) |
| Voiceprint | `synapse/voiceprint/` | Speaker check with WeSpeaker; embeddings only | [environment](2-environment-variables.md) |
| Console | `synapse/console/` | Staff gateway and React app | [console SSE](ref-console-sse.md) |
| Customer page | `synapse/customer/` | Chat and call page (demo overlay only) | [build by hand](3-build-by-hand.md) |
| MCP gateway | `synapse/mcpserver/` | One gateway to apps and MCP servers (`STACK_MCP=1`) | [environment](2-environment-variables.md) |
| Demo apps | `synapse/crm/`, `synapse/delivery/` | Mock CRM and delivery services behind MCP | [environment](2-environment-variables.md) |
| Security | `synapse/pki/`, `synapse/tls/`, `synapse/egress/` | Local CA, mTLS identities, allow-list egress proxy | [certs and secrets](2-certs-and-secrets.md) |
| Recovery gate | `synapse/recovery/`, `scripts/recovery_gate.py` | Host mTLS service that restarts one allow-listed broken service for the A2A agent | [recovery gate](ops/recovery-gate.md) |
| Setup CLI | `synapse/setup/`, `scripts/synapse` | init, doctor, rotate, trust-ca | [certs and secrets](2-certs-and-secrets.md) |
| Backup | `scripts/backup.sh` | Backup of the stores, nightly once you load the launchd job, with restore | [backup and restore](ops/backup-restore.md) |
| Observability | `synapse/tracing.py`, `synapse/otel.py` | Langfuse over OTLP; metrics through the OTel collector, Prometheus and Grafana, started by `STACK_OTEL=1 scripts/stack.sh otel` | [observability](ops/observability.md) |
