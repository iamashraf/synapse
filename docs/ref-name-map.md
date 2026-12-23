# Name map

The folder move renames loggers, scopes and service names by this table. The `new` column equals `old` until the move fills it.
`scripts/name_map.py --write` regenerates the tables. `tests/test_name_map.py` fails when a name in the code is missing here.

Loggers named `__name__` follow their module and are not listed. Third-party loggers set by a literal loop (`httpx`, `mem0`, `livekit.agents`) are listed.

## Loggers

| kind | old | new | where |
|---|---|---|---|
| logger | `anthropic` | `anthropic` | synapse/workers/common.py |
| logger | `dtmf-inputs` | `dtmf-inputs` | synapse/workers/common.py |
| logger | `httpcore` | `httpcore` | synapse/workers/common.py |
| logger | `httpcore2` | `httpcore2` | synapse/workers/common.py |
| logger | `httpx` | `httpx` | synapse/console/customers_api.py, synapse/console/sim_api.py, synapse/customer/__main__.py, synapse/workers/common.py |
| logger | `httpx2` | `httpx2` | synapse/workers/common.py |
| logger | `livekit.agents` | `livekit.agents` | synapse/providers/logfilter.py, synapse/workers/common.py |
| logger | `llm` | `llm` | synapse/workers/common.py |
| logger | `mem0` | `mem0` | synapse/memory/mem0_store.py |
| logger | `openai` | `openai` | synapse/workers/common.py |
| logger | `qdrant_client` | `qdrant_client` | synapse/memory/mem0_store.py |
| logger | `stt` | `stt` | synapse/workers/common.py |
| logger | `synapse.audit` | `synapse.audit` | synapse/audit/chain.py, synapse/audit/reasons.py |
| logger | `synapse.callstate` | `synapse.callstate` | synapse/callstate/app.py, synapse/callstate/graphexec.py, synapse/callstate/graphhost.py, synapse/callstate/pgconn.py, synapse/callstate/store.py, synapse/callstate/voiceprints.py |
| logger | `synapse.callstate.scores` | `synapse.callstate.scores` | synapse/callstate/scores.py |
| logger | `synapse.console` | `synapse.console` | 31 files in synapse/console |
| logger | `synapse.control.client` | `synapse.control.client` | synapse/control/client.py |
| logger | `synapse.control.engine` | `synapse.control.engine` | synapse/control/engine.py |
| logger | `synapse.control.service` | `synapse.control.service` | synapse/control/service.py |
| logger | `synapse.customer` | `synapse.customer` | synapse/customer/app.py |
| logger | `synapse.egress` | `synapse.egress` | synapse/egress/proxy.py |
| logger | `synapse.escalation` | `synapse.escalation` | synapse/escalation/engine.py |
| logger | `synapse.knowledge` | `synapse.knowledge` | 8 files in synapse/knowledge |
| logger | `synapse.knowledge.ground` | `synapse.knowledge.ground` | synapse/knowledge/ground/client.py, synapse/knowledge/ground/config.py, synapse/knowledge/ground/ingest_client.py, synapse/knowledge/ground/pastview.py, synapse/knowledge/ground/provider.py, synapse/knowledge/ground/router.py |
| logger | `synapse.knowledge.sync` | `synapse.knowledge.sync` | synapse/knowledge/sync/desired.py, synapse/knowledge/sync/dryrun.py, synapse/knowledge/sync/engine.py, synapse/knowledge/sync/plan.py, synapse/knowledge/sync/send.py |
| logger | `synapse.loop` | `synapse.loop` | synapse/studio/improve.py |
| logger | `synapse.memory` | `synapse.memory` | synapse/memory/__main__.py, synapse/memory/app.py |
| logger | `synapse.observer` | `synapse.observer` | synapse/control/__main__.py |
| logger | `synapse.policy` | `synapse.policy` | synapse/policy/engine.py, synapse/policy/service.py |
| logger | `synapse.providers` | `synapse.providers` | synapse/providers/factory.py |
| logger | `synapse.recovery` | `synapse.recovery` | synapse/recovery/server.py |
| logger | `synapse.studio` | `synapse.studio` | synapse/studio/audit.py, synapse/studio/seed.py |
| logger | `synapse.studio.assistant` | `synapse.studio.assistant` | synapse/studio/assistant/__main__.py, synapse/studio/assistant/model.py |
| logger | `synapse.tls` | `synapse.tls` | synapse/tls/asgi.py, synapse/tls/client.py |
| logger | `synapse.tls.proxy` | `synapse.tls.proxy` | synapse/tls/proxy.py |
| logger | `synapse.usage` | `synapse.usage` | synapse/usage.py |
| logger | `synapse.usage_store` | `synapse.usage_store` | synapse/usage_store.py |
| logger | `synapse.workers.chat` | `synapse.workers.chat` | synapse/workers/chat_inbound.py |
| logger | `synapse.workers.chat_verify` | `synapse.workers.chat_verify` | synapse/workers/chat_verify.py |
| logger | `synapse.workers.early_stt` | `synapse.workers.early_stt` | synapse/workers/early_stt.py |
| logger | `synapse.workers.knowledge` | `synapse.workers.knowledge` | synapse/workers/knowledge_escalation.py, synapse/workers/knowledge_record.py, synapse/workers/knowledge_search.py |
| logger | `tts` | `tts` | synapse/workers/common.py |
| logger | `uvicorn.access` | `uvicorn.access` | synapse/serving.py |
| logger | `uvicorn.error` | `uvicorn.error` | synapse/serving.py |

## Tracer scopes

| kind | old | new | where |
|---|---|---|---|
| tracer scope | `synapse.memory` | `synapse.memory` | synapse/workers/agent.py |
| tracer scope | `synapse.moments` | `synapse.moments` | synapse/tracing.py |
| tracer scope | `synapse.observer` | `synapse.observer` | synapse/control/__main__.py |
| tracer scope | `synapse.pending` | `synapse.pending` | synapse/tracing.py |
| tracer scope | `synapse.scratch` | `synapse.scratch` | synapse/tracing.py |
| tracer scope | `synapse.service` | `synapse.service` | synapse/tracing.py |
| tracer scope | `synapse.studio.assistant` | `synapse.studio.assistant` | synapse/studio/assistant/__main__.py |

## Meter scopes

| kind | old | new | where |
|---|---|---|---|
| meter scope | `synapse.audit.chain` | `synapse.audit.chain` | synapse/audit/chain.py |
| meter scope | `synapse.callstate.app` | `synapse.callstate.app` | synapse/callstate/app.py |
| meter scope | `synapse.callstate.pgconn` | `synapse.callstate.pgconn` | synapse/callstate/pgconn.py |
| meter scope | `synapse.callstate.timedlock` | `synapse.callstate.timedlock` | synapse/callstate/timedlock.py |
| meter scope | `synapse.escalation.engine` | `synapse.escalation.engine` | synapse/escalation/engine.py |
| meter scope | `synapse.knowledge.ground.telemetry` | `synapse.knowledge.ground.telemetry` | synapse/knowledge/ground/telemetry.py |
| meter scope | `synapse.otel` | `synapse.otel` | synapse/otel.py |
| meter scope | `synapse.studio.assistant.worker` | `synapse.studio.assistant.worker` | synapse/studio/assistant/worker.py |
| meter scope | `synapse.tracing` | `synapse.tracing` | synapse/tracing.py |
| meter scope | `synapse.usage` | `synapse.usage` | synapse/usage.py |
| meter scope | `synapse.usage_store` | `synapse.usage_store` | synapse/usage_store.py |
| meter scope | `synapse.workers.human` | `synapse.workers.human` | synapse/workers/human.py |
| meter scope | `synapse.workers.turn_trace` | `synapse.workers.turn_trace` | synapse/workers/turn_trace.py |

## Langfuse services

| kind | old | new | where |
|---|---|---|---|
| langfuse service | `callstate` | `callstate` | synapse/callstate/app.py |
| langfuse service | `knowledge` | `knowledge` | synapse/knowledge/app.py |
| langfuse service | `mcp` | `mcp` | synapse/mcpserver/app.py |
| langfuse service | `memory` | `memory` | synapse/memory/app.py |
| langfuse service | `observer` | `observer` | synapse/control/__main__.py |
| langfuse service | `studio-assistant` | `studio-assistant` | synapse/studio/assistant/__main__.py |
| langfuse service | `synapse-worker` | `synapse-worker` | synapse/workers/common.py |
| langfuse service | `synapse-worker-main` | `synapse-worker-main` | synapse/workers/agent.py |

## OTel services

| kind | old | new | where |
|---|---|---|---|
| otel service | `agent` | `agent` | deploy/compose.otel.yaml |
| otel service | `callstate` | `callstate` | deploy/compose.otel.yaml |
| otel service | `console` | `console` | deploy/compose.otel.yaml |
| otel service | `crm` | `crm` | deploy/compose.mcp-apps.yaml |
| otel service | `delivery` | `delivery` | deploy/compose.mcp-apps.yaml |
| otel service | `knowledge` | `knowledge` | deploy/compose.otel.yaml |
| otel service | `mcp` | `mcp` | deploy/compose.mcp-apps.yaml |
| otel service | `memory` | `memory` | deploy/compose.otel.yaml |
| otel service | `observer` | `observer` | deploy/compose.otel.yaml |
| otel service | `studio` | `studio` | deploy/compose.otel.yaml |
| otel service | `studio-assistant` | `studio-assistant` | deploy/compose.otel.yaml |

## Langfuse saved views

| kind | old | new | where |
|---|---|---|---|
