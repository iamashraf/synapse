# Module map

Where each capability lives in the code, and the doc that explains it. Back to the [README](../README.md).

| Capability | Module | What it does | Doc |
|---|---|---|---|
| Call state | `synapse/callstate/` | Call record, masked transcript, flow position, policy | [call path](ref-call-path.md) |
| Agent worker | `synapse/workers/` | LiveKit session: VAD, STT, LLM, TTS, tools, handoffs | [call path](ref-call-path.md) |
| Studio | `synapse/studio/` | Versioned blocks, lifecycle, HMAC-protected bundle | [build by hand](3-build-by-hand.md) |
| Prompts and loop | `prompts/`, `synapse/prompts/`, `synapse/loop/` | Versioned prompts; improvement loop stops at candidate | [prompt releases](3-prompt-releases.md) |
| Evals and red team | `synapse/evals/`, `synapse/redteam/`, `synapse/sim/` | Judge, gates, forced attacks, simulated callers | [testing](4-testing.md) |
| Providers | `synapse/providers/` | Roles to Claude or Ollama, caching, gating | [models](2-models.md) |
| Memory | `synapse/memory/` | SQLite plus Mem0 on embedded Qdrant | [memory](ops/memory.md) |
| Knowledge | `synapse/knowledge/` | FTS5 plus bge cosine, refusal gate, citations | [build by hand](3-build-by-hand.md) |
| Voiceprint | `synapse/voiceprint/` | Speaker check with WeSpeaker; embeddings only | [environment](2-environment-variables.md) |
| Console | `synapse/console/` | Staff gateway and React app | [console SSE](ref-console-sse.md) |
| Customer page | `synapse/customer/` | Chat and call page (demo overlay only) | [build by hand](3-build-by-hand.md) |
| MCP gateway | `synapse/mcpserver/` | One gateway to apps and MCP servers (`STACK_MCP=1`) | [environment](2-environment-variables.md) |
| Demo apps | `synapse/crm/`, `synapse/delivery/` | Mock CRM and delivery services behind MCP | [environment](2-environment-variables.md) |
| Security | `synapse/pki/`, `synapse/tls/`, `synapse/egress/` | Local CA, mTLS identities, allow-list egress proxy | [certs and secrets](2-certs-and-secrets.md) |
| Setup CLI | `synapse/setup/`, `scripts/synapse` | init, doctor, rotate, trust-ca | [certs and secrets](2-certs-and-secrets.md) |
| Backup | `scripts/backup.sh` | Backup of the stores, nightly once you load the launchd job, with restore | [backup and restore](ops/backup-restore.md) |
| Observability | `synapse/tracing.py`, `synapse/otel.py` | Langfuse over OTLP; collector built, not enabled | [observability](ops/observability.md) |
