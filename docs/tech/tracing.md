# Tracing and usage events

Mode: explanation. Every call becomes one Langfuse session and one trace. Text is masked before it leaves a process. Langfuse is the only trace store. A second, operator-only path (metrics and logs over OTLP to a collector) is built but not switched on. This page explains how the trace joins across services and where content is held back.

For setup commands see [ops/observability.md](../ops/observability.md). For the call itself see [ref-call-path.md](../ref-call-path.md).

## One call, one session, one trace

Call-state starts the trace. When `POST /calls` creates a call it stores the creation span's trace id and span id on the call (`synapse/callstate/app.py:2416`, `:2430`). It keeps them only when the span is sampled (`app.py:2337`). Every provider uses `ALWAYS_ON` so the creation span is sampled (`synapse/tracing.py:552`).

`call_attributes` stamps `langfuse.session.id` and `gen_ai.conversation.id` with the call id, plus the agent name (`tracing.py:67`). That is what groups spans into one Langfuse session. `CallSpanProcessor` adds them to every span in the worker, root or child (`tracing.py:71`, `synapse/workers/common.py:1325`).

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

Call-state builds a W3C `traceparent` from the stored ids and puts it in the worker's dispatch metadata (`app.py:2320`, `:2321`). The worker accepts it only when it matches the strict pattern, and it sets the sampled flag (`synapse/workers/common.py:1260`, `:1263`, `:1270`). `adopt_call_trace` then makes it the current context (`common.py:1273`).

Other services pass the header on. `inject_headers` writes the current context into a request's headers, unless its span is unsampled: a call request's scratch span is never exported, so a link to it would dangle (`tracing.py:568`). It is used by the console, the control client, the memory service and the worker's HTTP client (`synapse/console/callstate_client.py:137`, `synapse/control/client.py:33`, `synapse/memory/app.py:50`, `synapse/workers/common.py:101`). The console continues an incoming `traceparent` for its upstream calls (`synapse/console/calls_api.py:391`).

An incoming `traceparent` is never trusted as a parent on a service route. `_TraceRequests` turns a valid header into a link (`tracing.py:730`). Only a call that call-state's `POST /calls` created is a fresh root: it starts the call's trace (`tracing.py:762`). The handler runs on a sampled span that is never exported itself. At the end, a copy with the same ids exports only if a call is stored with those ids (`tracing.py:799`). A refused creation (origin, rate limit, a line nobody serves, a failed dispatch) is not a call and exports nothing. The `http.server.request.duration` metric still counts it by status, and the audit log keeps the reason. Every other call request runs on an unexported scratch span until the handler says whether it carried a valid credential for that call (`tracing.py:807`). Every exported span belongs to a call or a chat:

- Call-state finds the call's root from its own store (`tracing.py:595`, `:765`). The request exports under that root once the caller or worker credential check marked it `CALL_AUTHED`.
- Memory keeps no trace. Its credential check asks call-state's `/calls/{id}/state`, which answers with the call's `traceparent` (`app.py:3170`). `join_call` then marks the request and sets its root (`tracing.py:680`, `synapse/memory/app.py:248`).
- Knowledge and the MCP server trace routes that carry no call id in the path (`trace_requests(..., paths=...)`). Knowledge traces `/search`, MCP traces `/mcp`. Such a request exports only after its handler calls `join_call`, which takes the call id and the root from call-state's answer. Knowledge joins on call-state's `/state` answer. MCP joins on the `traceparent` in call-state's `tool-check` grant. A refused credential, an unknown call or a refused tool check exports nothing, so a search or a tool hop never exists apart from a call.
- Coverage note: a relayed bank action (`relay` in `mcpserver/app.py`) asks no tool check, so the MCP server joins nothing for it, and the action body goes back to the model, so it carries no `traceparent`. A refused tool check joins nothing at MCP, and call-state does not export it either (`tool_check` sets no `CALL_AUTHED`). Neither is a dangling trace. The worker's `tool.call` moment and the audit record are the trace of a refusal.
- The studio opens no spans here. Its Builder chat is traced as the `assistant.turn` root in studio-assistant (Task 6b), which has no stored chat trace to join.
- `knowledge` and `mcp` never call `use_moments`, so a span emitted outside a request exports nothing there (a test pins it).
- CRM and delivery are mock backends with no PKI identity and open no Langfuse spans. The MCP span covers the tool hop, and MCP already forwards `traceparent` to them.
- A staff request that passed the staff token check exports as a root linked to the call's root (D2, `tracing.py:826`).
- Any other request exports nothing: no credential, a refused one, another call's, an unknown or malformed call id.

```mermaid
flowchart TD
    A[Request on /calls route] --> P{POST /calls}
    P -->|yes| R[fresh root: the call's trace starts]
    P -->|no| B{call's root known: call-state store, or memory via call-state's answer}
    B -->|no| F[nothing exported]
    B -->|yes| C[span built off the export path]
    C --> D{valid credential bound to this call}
    D -->|yes| J[export under the call's root]
    D -->|no| K[staff token checked: root linked to the call; otherwise nothing exported]
```

Look for: the stored root is only a candidate parent. The auth check decides (`tracing.py:807`).

While the handler runs, the unexported span already sits under the call's trace. Log lines written inside a call route therefore carry the call's trace id. That span is only a carrier of ids: it is never the parent of an exported span. It is recorded but not sampled (`tracing.py:701`), so a metric recorded inside the route, such as an outgoing HTTP call, gets no exemplar pointing at it.

- `emit_span` inside a call route exports only once the request is authenticated for that call. That is `CALL_AUTHED` from the caller or worker credential check, or `STAFF_AUTHED` from the staff token check (`staff_auth.py`). The span then hangs on the call's root span (`tracing.py:634`).
- Before that check, or for another call's id, `emit_span` exports nothing. The rule is in `emit_span` itself, so a future handler cannot break it by emitting too early. A move for another call inside a call route is dropped, not exported under the wrong trace.
- Outside any call request, call-state's moments (the escalation tick, a staff queue route) hang on their call's stored root, looked up by call id (`tracing.py:642`). No call id or no stored root: nothing is exported.
- Staff-route escalation moves join the call's trace only when the staff token check set the marker. Every `/staff/calls/{id}` route runs that check as a dependency before its handler.
- An old row has a trace id but no valid root span id (stored before span ids were kept). The root id is made before the handler runs. At the end of a request marked `CALL_AUTHED`, call-state first sets the row's root id to it, only if the row still holds the value read at the start (`app.py:2344`). Only then does the request export, as the call's root with that id (`tracing.py:814`). A busy lock (bounded wait), a failed write or another request that set its id first: the request exports nothing, so a call never gets a second root. If the root export raises, the row is set back. Until a root is kept, staff requests and off-request moments for that call export nothing.
- A moment that hangs on a root exported only at the request's end (a created call, an old row's adoption) waits for it. It exports after the root, or not at all (`tracing.py:652`, `:665`).
- Tradeoff: an unauthenticated request's log lines show the call's trace id, though nothing of that request is exported.

The exported request span's context is left in the ASGI scope under `REQUEST_CONTEXT`. The operator path uses it as the exemplar of the request metric (see below).

## What is masked before export

`MaskingExporter` is the last step before Langfuse (`tracing.py:490`). It copies each span and runs every attribute and event through `_mask` (`tracing.py:455`, `:511`). The rules are default-deny:

- `SPAN_KEYS` (exact keys, each with one allowed value shape) pass only when the value fits (`tracing.py:175`, `:215`).
- `synapse.turn.*` keys pass only with a number or a closed value (`tracing.py:157`).
- `PLAIN_KEYS` and `PLAIN_PREFIXES` pass as written: ids, counts, model names (`tracing.py:126`).
- Any other string goes through `mask_text`: secrets, the mask library, keypad runs, card numbers, last four, digit words (`tracing.py:100`).
- Exception text, status text and transcript attributes count as content (`tracing.py:59`, `:234`).
- A tool result passes only when its tool is `public`; a studio tool shows only its public fields (`tracing.py:268`, `:287`).
- A PIN said in pieces across spans of one call is masked piece by piece (`tracing.py:428`).

If masking fails on one value, that value becomes `[content withheld]` and the batch still goes (`tracing.py:449`).

Langfuse prices any span that has a model. Only `llm_request` keeps the model and token usage (`tracing.py:471`, `:513`). A model that costs nothing locally gets a zero cost row (`tracing.py:481`, `:516`).

## Moment spans

`emit_span` writes a short span for one moment, such as an escalation move, a handoff or a filler (`tracing.py:622`). It keeps only `SPAN_KEYS` with a valid shape, and never raises (`tracing.py:647`, `:658`). It needs `use_moments(provider)` called in the process, or it is a no-op (`tracing.py:586`). Call-state and the worker do (`synapse/callstate/app.py:1278`, `synapse/workers/common.py:1334`).

## The operator path is built but not enabled

`synapse/otel.py` sends metrics and logs over OTLP to an `otel-collector`, with a Prometheus scrape endpoint for metrics (`deploy/otel/collector.yaml`). It sends no spans: Langfuse is the only trace store, so a request has one trace id. It is off by default. `setup` returns `None` when `OTEL_EXPORTER_OTLP_ENDPOINT` is empty (`otel.py:204`). `deploy/compose.otel.yaml` sets that variable only under `STACK_OTEL=1` (`scripts/stack.sh:103`).

Both images are held. `otel-collector` and `jaeger` have `approved = false` in `deploy/manifest.toml` (lines 183 to 192), and `stack.sh otel` refuses until the owner flips that (`stack.sh:600`, `:922`). Prometheus itself is not a service here. The collector only exposes a scrape endpoint (`deploy/otel/collector.yaml`).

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
| `make_provider` | `synapse/tracing.py:542` | Langfuse OTLP provider with the masking exporter, or `None` |
| `CallSpanProcessor` | `synapse/tracing.py:71` | Stamp call id and agent on each span |
| `MaskingExporter` | `synapse/tracing.py:490` | Mask every span before export |
| `trace_requests` | `synapse/tracing.py:866` | Add the request-span middleware |
| `inject_headers` | `synapse/tracing.py:568` | Write `traceparent` into outgoing headers |
| `emit_span` | `synapse/tracing.py:622` | One safe moment span |
| `adopt_call_trace` | `synapse/workers/common.py:1273` | Worker joins the call's trace |
| `setup` | `synapse/otel.py:195` | Start the operator path (metrics and logs), if configured |
| `emit` | `synapse/usage.py:175` | Send one usage event to log, sinks and ledger |
