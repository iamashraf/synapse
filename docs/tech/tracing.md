# Tracing and usage events

Mode: explanation. Every call becomes one Langfuse session and one trace. Text is masked before it leaves a process. Langfuse is the only trace store. A second, operator-only path (metrics and logs over OTLP to a collector) is built but not switched on. This page explains how the trace joins across services and where content is held back.

For setup commands see [ops/observability.md](../ops/observability.md). For the call itself see [ref-call-path.md](../ref-call-path.md).

## One call, one session, one trace

Call-state starts the trace. When `POST /calls` creates a call it stores the creation span's trace id and span id on the call (`synapse/callstate/app.py:2384`, `:2397`). It keeps them only when the span is sampled (`app.py:2327`). Every provider uses `ALWAYS_ON` so the creation span is sampled (`synapse/tracing.py:539`).

`call_attributes` stamps `langfuse.session.id` and `gen_ai.conversation.id` with the call id, plus the agent name (`tracing.py:54`). That is what groups spans into one Langfuse session. `CallSpanProcessor` adds them to every span in the worker, root or child (`tracing.py:58`, `synapse/workers/common.py:1325`).

```mermaid
flowchart LR
    CS[Call-state creates call] -->|trace id, span id stored| M[Dispatch metadata traceparent]
    M --> W[Worker adopts trace]
    W --> S[Session, turn, llm, tool spans]
    CS --> R[Request spans for the call's routes]
    S --> MX[MaskingExporter]
    R --> MX
    MX --> LF[Langfuse OTLP endpoint]
```

Look for: call-state and the worker both end in one masked exporter, and both hang under the stored trace.

## The traceparent across services

Call-state builds a W3C `traceparent` from the stored ids and puts it in the worker's dispatch metadata (`app.py:2310`, `:2311`). The worker accepts it only when it matches the strict pattern, and it sets the sampled flag (`synapse/workers/common.py:1260`, `:1263`, `:1270`). `adopt_call_trace` then makes it the current context (`common.py:1273`).

Other services pass the header on. `inject_headers` writes the current context into a request's headers (`tracing.py:555`). It is used by the console, the control client, the memory service and the worker's HTTP client (`synapse/console/callstate_client.py:137`, `synapse/control/client.py:33`, `synapse/memory/app.py:50`, `synapse/workers/common.py:101`). The console continues an incoming `traceparent` for its upstream calls (`synapse/console/calls_api.py:391`).

An incoming `traceparent` is never trusted as a parent on a service route. `_TraceRequests` makes each request span a fresh root, and turns a valid header into a link (`tracing.py:597`, `:617`). For a call's own route in call-state, the parent is the stored trace (`tracing.py:609`, `:627`). Anyone who knows a call id can reach the route, so the span joins the call's trace only when the handler marked the request as authenticated for that call (`tracing.py:655`, `:676`). Otherwise it exports as a fresh root (`tracing.py:678`).

```mermaid
flowchart TD
    A[Request on /calls route] --> B{stored trace for this call}
    B -->|no| F[fresh root, header becomes a link]
    B -->|yes| C[span built off the export path]
    C --> D{valid credential bound to this call}
    D -->|yes| J[export under the call's trace]
    D -->|no| K[export as fresh root, staff routes link to the call]
```

Look for: the stored trace is only a candidate parent. The auth check decides (`tracing.py:676`, `:677`).

While the handler runs, the unexported span already sits under the call's trace. Log lines, moment spans and metrics recorded inside a call route therefore carry the call's trace id.

- An authenticated request exports its span into the call's trace, as before.
- An unauthenticated request still exports nothing into the call's trace. Its request span is a fresh root.
- Tradeoff: that request's log lines show the call's trace id, though its request span is not in that trace. A span the handler emits before auth is known would also land in the call's trace. Call-state emits moment spans only after the credential check.
- A moment span's parent is the unexported span, so in Langfuse it hangs off a parent id that is not in the trace.

The exported request span's context is left in the ASGI scope under `REQUEST_CONTEXT`. The operator path uses it as the exemplar of the request metric (see below).

## What is masked before export

`MaskingExporter` is the last step before Langfuse (`tracing.py:477`). It copies each span and runs every attribute and event through `_mask` (`tracing.py:442`, `:498`). The rules are default-deny:

- `SPAN_KEYS` (exact keys, each with one allowed value shape) pass only when the value fits (`tracing.py:162`, `:202`).
- `synapse.turn.*` keys pass only with a number or a closed value (`tracing.py:144`).
- `PLAIN_KEYS` and `PLAIN_PREFIXES` pass as written: ids, counts, model names (`tracing.py:113`).
- Any other string goes through `mask_text`: secrets, the mask library, keypad runs, card numbers, last four, digit words (`tracing.py:87`).
- Exception text, status text and transcript attributes count as content (`tracing.py:46`, `:221`).
- A tool result passes only when its tool is `public`; a studio tool shows only its public fields (`tracing.py:255`, `:274`).
- A PIN said in pieces across spans of one call is masked piece by piece (`tracing.py:415`).

If masking fails on one value, that value becomes `[content withheld]` and the batch still goes (`tracing.py:436`).

Langfuse prices any span that has a model. Only `llm_request` keeps the model and token usage (`tracing.py:458`, `:500`). A model that costs nothing locally gets a zero cost row (`tracing.py:468`, `:503`).

## Moment spans

`emit_span` writes a short span for one moment, such as an escalation move, a handoff or a filler (`tracing.py:577`). It keeps only `SPAN_KEYS` with a valid shape, and never raises (`tracing.py:581`, `:587`). It needs `use_moments(provider)` called in the process, or it is a no-op (`tracing.py:570`). Call-state and the worker do (`synapse/callstate/app.py:1278`, `synapse/workers/common.py:1334`).

## The operator path is built but not enabled

`synapse/otel.py` sends metrics and logs over OTLP to an `otel-collector`, with a Prometheus scrape endpoint for metrics (`deploy/otel/collector.yaml`). It sends no spans: Langfuse is the only trace store, so a request has one trace id. It is off by default. `setup` returns `None` when `OTEL_EXPORTER_OTLP_ENDPOINT` is empty (`otel.py:204`). `deploy/compose.otel.yaml` sets that variable only under `STACK_OTEL=1` (the `STACK_OTEL_ENDPOINT` export in `scripts/stack.sh`).

The three images are held. `otel-collector`, `prometheus` and `grafana` have `approved = false` in `deploy/manifest.toml`, and `stack.sh otel` refuses until the owner flips that (`otel_gate` in `scripts/stack.sh`). The collector exposes a scrape endpoint (`deploy/otel/collector.yaml`) that the `prometheus` service reads.

This path has its own allow-list: a metric label not in `METRIC_KEYS` or `DOMAIN_KEYS` is dropped, not masked. Logs keep only a masked, cut format string for `synapse` and `uvicorn.error` loggers. A log line carries the trace and span ids of the current Langfuse span.

`http.server.request.duration` is recorded after the request ends, outside any span. It takes its exemplar from the Langfuse request span that `_TraceRequests` left in `scope[REQUEST_CONTEXT]`. On a call-state call route that joined the call's trace, the exemplar is the call's trace id. A route with no request span (health probes, non-call routes) records no exemplar.

## Usage events

Every model request emits one `UsageEvent`: counts, ids, names and cost in micro-dollars, never text (`synapse/usage.py:118`). `emit` writes it to the log, any added sink, and the durable ledger (`usage.py:175`). A failing sink is logged and swallowed. The ledger is a SQLite file `USAGE_DB` (`synapse/usage_store.py:1`, `deploy/compose.yaml:118`). A live request never waits on the file. A background thread writes the events (`usage_store.py:5`).

The scope in `usage.py:101` supplies `call_id`, so a call's total cost is the sum of its events by id.

## Checking a call is complete

`scripts/check_trace_completeness.py CALL_ID` reads Langfuse (GET only) and reports `MISSING` for each expected span name. The default names are `agent_session`, `llm_request`, `handoff`, `turn.cost`, `tool.call`, `flow.transition` and `escalation.move` (`scripts/check_trace_completeness.py:17`). A call that never escalated needs `--names`.

## Not covered

- Where each span name is opened inside LiveKit's agent session. Only the exporter and the call-state side were read.
- The Langfuse server setup (compose services, keys). See [2-certs-and-secrets.md](../2-certs-and-secrets.md).
- Whether `synapse/workers/common.py:1325` is the only place `CallSpanProcessor` is attached. One caller was seen.

## Entry points

| Symbol | File:line | What it does |
|---|---|---|
| `make_provider` | `synapse/tracing.py:529` | Langfuse OTLP provider with the masking exporter, or `None` |
| `CallSpanProcessor` | `synapse/tracing.py:58` | Stamp call id and agent on each span |
| `MaskingExporter` | `synapse/tracing.py:477` | Mask every span before export |
| `trace_requests` | `synapse/tracing.py:714` | Add the request-span middleware |
| `inject_headers` | `synapse/tracing.py:555` | Write `traceparent` into outgoing headers |
| `emit_span` | `synapse/tracing.py:577` | One safe moment span |
| `adopt_call_trace` | `synapse/workers/common.py:1273` | Worker joins the call's trace |
| `setup` | `synapse/otel.py:195` | Start the operator path (metrics and logs), if configured |
| `emit` | `synapse/usage.py:175` | Send one usage event to log, sinks and ledger |
