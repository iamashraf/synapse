# Observability runbook: OpenTelemetry endpoints and masking

Every Synapse service sends spans, metrics and logs to `otel-collector` (ADR 0130). This path is for operators and on-call tools. Langfuse keeps its own path and its own masking (ADR 0013).

## Start it: the owner's approval first

`otel-collector` and `jaeger` sit behind the compose profile `otel`. `scripts/stack.sh up` never starts them, so the rest of the stack runs without them. Until they run, every service's export fails and is dropped; calls are unaffected.

1. The owner reviews the two `[[image]]` entries `otel-collector` and `jaeger` in `deploy/manifest.toml` (source, digest, build date).
2. The owner sets `approved = true` on both and commits.
3. `scripts/stack.sh otel` starts both beside the running stack. It refuses while either entry is unapproved (`verify_manifest.py approved --profile otel`).

## Endpoints

| What | Where | Notes |
|---|---|---|
| OTLP in | `http://otel-collector:4318` (offline network) | HTTP only; not published |
| Prometheus scrape | `http://127.0.0.1:8889/metrics` | `job` is the service name, `instance` the process |
| Jaeger UI and API | `http://127.0.0.1:16687` | In memory, 5000 traces |
| Logs | `results/stack/otel/synapse.jsonl` | OTLP JSON, one batch per line; 5 files of 32 MB |

Service names match compose: `agent`, `callstate`, `console`, `memory`, `knowledge`, `studio`, `observer`. `tts` and Whisper (`stt`) run outside the app image. They show up as the agent's client calls (`server.address` `tts` or `host.containers.internal`).

## Signals

- `http.server.request.duration`: method, route template, status, `error.type`.
- `http.client.request.duration`: method, `server.address`, `server.port`, status, `error.type`.
- `process.cpu.time`, `process.memory.usage`, `process.thread.count`, `cpython.gc.collections`.
- `gen_ai.client.token.usage`, `gen_ai.client.operation.duration`: model, operation, provider, token type.
- `lk.agents.*`: livekit's turn latency and usage counters (agent only).

Logs: the root logger's level applies. The agent logs INFO; services that set no level send WARNING and up, plus uvicorn's error lines. On call-state and memory call routes a log line's `trace_id` is the Langfuse request span's, which is not in Jaeger.

## Masking rules

Each signal passes an allow-list in `synapse/otel.py`. A key that is not listed is dropped, not masked.

| Signal | Kept | Dropped |
|---|---|---|
| Span | `SPAN_KEYS`, `gen_ai.usage.*`, `synapse.turn.*`, every string through `mask_text` | Call, customer, room and participant ids; URLs; prompts and transcripts; events; status text |
| Metric | `METRIC_KEYS` labels | Every other label, on every instrument (livekit's `room_id` and `job_id` too) |
| Log | Body through `mask_text`, query strings cut; `exception.type` | `extra` fields, code paths, exception message and stack trace |

`mask_text` withholds PINs, card numbers, keypad runs, secrets and customer ids. It does not remove ordinary words, so a library that logs caller speech at INFO would pass it. livekit logs speech as `lk.pii.*` extras, which are dropped.

## When something is wrong

- **No data.** Check `OTEL_EXPORTER_OTLP_ENDPOINT` in the service (`podman exec <c> env | grep OTEL`) and that `otel-collector` runs. It has no health check: read `podman logs synapse-otel-collector-1`.
- **A new attribute is missing.** It is not on the allow-list. Add the key in `synapse/otel.py` only if it can never hold text or an id, with a test in `tests/test_otel.py`.
- **Stop it.** `podman stop synapse-otel-collector-1 synapse-jaeger-1`. Nothing else depends on them.
- **Turn it off.** Remove `OTEL_EXPORTER_OTLP_ENDPOINT` from `x-otel` in `deploy/compose.yaml` and recreate the services. Langfuse is unaffected.

## Decisions in force (2026-11-27)

- Jaeger stays the operators' span store. Langfuse is not fed from the collector.
- Call ids stay off the collector path: a Jaeger span cannot be matched to a Langfuse session.
- No queryable log store for now. Logs stay in the rotating files.
- **Next CA roll checklist:** add an `otel-collector` identity (server, DNS `otel-collector`) to `synapse/pki/spec.py` before `new-ca`. Then serve the collector over mTLS and drop its plain-hop entry from `tests/test_mtls_hops.py`.
