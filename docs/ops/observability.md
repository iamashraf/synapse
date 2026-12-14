# Observability runbook: OpenTelemetry endpoints and masking

With telemetry on, every Synapse service sends metrics and logs to `otel-collector`. It is off by default. This path is for operators and on-call tools. Spans go to Langfuse only, the one trace store, with its own masking.

## Start it: the owner's approval first

`otel-collector` and `jaeger` sit behind the compose profile `otel`. The services' collector address lives in `deploy/compose.otel.yaml`. `scripts/stack.sh up` layers neither, so by default nothing exports.

1. The owner reviews the `[[image]]` entries `otel-collector` and `jaeger` in `deploy/manifest.toml` (source, digest, build date).
2. The owner sets `approved = true` on both and commits. Until then `scripts/setup.sh` does not pull them and `stack.sh up` does not need them (`verify_manifest.py refs`).
3. If the VM lacks them, `scripts/setup.sh` pulls both by digest.
4. `scripts/stack.sh otel` runs `up` with `STACK_OTEL=1`: it layers the overlay and profile, starts the two services and recreates the app services with the collector's address. It refuses while either entry is unapproved (`verify_manifest.py approved --all`). So does any other compose call naming them, and a caller's `COMPOSE_PROFILES` is ignored.
5. Keep `STACK_OTEL=1` on later `up` and `recreate` calls. Without it the services are recreated with telemetry off.

## Endpoints

| What | Where | Notes |
|---|---|---|
| OTLP in | `http://otel-collector:4318` (offline network) | HTTP only; not published |
| Prometheus scrape | `http://127.0.0.1:8889/metrics` | `job` is the service name, `instance` the process |
| Jaeger UI and API | `http://127.0.0.1:16687` | Empty: services send no spans to the collector |
| Logs | `results/stack/otel/synapse.jsonl` | OTLP JSON, one batch per line; 5 files of 32 MB |

Service names match compose: `agent`, `callstate`, `console`, `memory`, `knowledge`, `studio`, `observer`. `tts` and Whisper (`stt`) run outside the app image and show up as the agent's client calls (`server.address` `tts` or `host.containers.internal`).

## Signals

- `http.server.request.duration`: method, route template, status, `error.type`.
- `http.client.request.duration`: method, `server.address`, `server.port`, status, `error.type`.
- `process.cpu.time`, `process.memory.usage`, `process.thread.count`, `cpython.gc.collections`.
- `gen_ai.client.token.usage`, `gen_ai.client.operation.duration`: model, operation, provider, token type.
- `lk.agents.*`: livekit's turn latency and usage counters (agent only).
- `synapse.moments`: every moment span built, by moment name and a few enum labels. A moment dropped before a span is built (its call has no stored root) is not a moment and is not counted. The exemplar opens the span in Langfuse and is set only when the span was exported, so with Langfuse off the count stays right and has no exemplar.
- `synapse.budget.refusals`: one count per refused or would-refuse request and budget, by the budget's config name (`synapse.budget.kind`), with `shadow` as outcome when the budget only logs. A LIVE request counts every budget that is over its cap, so two overlapping budgets give two counts for one request. A ledger reservation (non-LIVE) counts the first budget that would pass its cap, and in shadow every one. A ledger that cannot be used (no store, a sqlite error, an unknown LIVE status) counts once under kind `unavailable`, which no budget may be named: it reads as an outage, not as budget exhaustion.
- `synapse.escalation.to_human`: new escalations to a person by trigger, including a supervisor taking a call from the AI (`supervisor_flag`). A move of an open escalation is not counted.

Logs follow the root logger's level. The agent logs INFO. Services that set no level send WARNING and up, plus uvicorn's error lines. A log line's `trace_id` is the current Langfuse span's. On a call-state call route it is the call's trace, even for a request that was not authenticated. Such a request exports no span at all. So does a refused `POST /calls` (no call was made): its lines carry a trace id that Langfuse never receives.

The request metric's exemplar is the Langfuse request span's trace id, so an exemplar opens the same trace in Langfuse. Routes with no Langfuse request span record no exemplar.

## Masking rules

Each signal passes an allow-list in `synapse/otel.py`. A key that is not listed is dropped, not masked.

| Signal | Kept | Dropped |
|---|---|---|
| Metric | `METRIC_KEYS` and `DOMAIN_KEYS` labels; an exemplar keeps its trace and span ids only | Every other label, on every instrument (livekit's `room_id` and `job_id` too) |
| Log | Level, logger name, trace and span ids, `exception.type`. For `synapse.*` and `uvicorn.error` only: the format string (never its arguments) through `mask_text`, cut at a `?` and at 160 characters | Every other logger's body, formatted arguments, `extra` fields, code paths, exception message and stack trace |

`mask_text` withholds PINs, card numbers, keypad runs, secrets and customer ids. Names and free words stay out by structure: only format strings leave, and Synapse code never logs an f-string (`tests/test_otel.py`).

## When something is wrong

- **No data.** Check `OTEL_EXPORTER_OTLP_ENDPOINT` in the service (`podman exec <c> env | grep OTEL`) and that `otel-collector` runs. It has no health check: read `podman logs synapse-otel-collector-1`.
- **A new attribute is missing.** It is not on the allow-list. Add the key in `synapse/otel.py` only if it can never hold text or an id, with a test in `tests/test_otel.py`.
- **Stop it.** `podman stop synapse-otel-collector-1 synapse-jaeger-1`. Nothing else depends on them.
- **Turn it off.** `scripts/stack.sh up` without `STACK_OTEL=1` recreates the services without the collector's address. Langfuse is unaffected.
