# Tracing and usage events

Mode: explanation. Every call becomes one Langfuse session and one trace. Text is masked before it leaves a process. Langfuse is the only trace store. A second, operator-only path (metrics and logs over OTLP to a collector, plus the Builder chat's spans, which the collector forwards to Langfuse) is built but not switched on. This page explains how the trace joins across services and where content is held back.

For setup commands see [ops/observability.md](../ops/observability.md). For the call itself see [ref-call-path.md](../ref-call-path.md).

## One call, one session, one trace

Call-state starts the trace. When `POST /calls` creates a call it stores the creation span's trace id and span id on the call (`synapse/callstate/app.py:2437`, `:2451`). It keeps them only when the span is sampled (`app.py:2339`). Call-state's provider uses `ALWAYS_ON`, so the creation span is sampled (`synapse/tracing.py:636`).

No other process starts a trace. The worker, the worker's main process, the observer and memory use `UNDER_CALL`: a span with no sampled parent is dropped (`tracing.py:620`, `make_provider(..., roots=False)`). So livekit's own `job_entrypoint` span, a worker job with no `traceparent`, an observer line with no stored root and a `memory.extract` job with no root export nothing. They never become a trace of their own that only shares the session id. livekit's `job_shutdown` (an explicit child of `job_entrypoint`) and its children `session_end_upload`, `room_disconnect` and the `shutdown_callback` wrapper are dropped too. Our shutdown work still exports, because `finish` adopts the call's trace again inside that callback.

`call_attributes` stamps `langfuse.session.id` and `gen_ai.conversation.id` with the call id, plus the agent name (`tracing.py`). That is what groups spans into one Langfuse session. `CallSpanProcessor` adds them to every span in the worker, root or child (`synapse/workers/common.py:1351`).

Every span also carries Langfuse's labels, so the built-in dashboards filter by build and posture:

| Key | Value | Source |
|---|---|---|
| `langfuse.release` | the short commit synapse-app was built from, or `unknown` | `SYNAPSE_RELEASE`: `stack.sh` reads the image's `org.opencontainers.image.revision` label on every compose call |
| `langfuse.environment` | `stack`, `demo` or `test` | `SYNAPSE_TRACE_ENV`: `stack.sh` from `STACK_DEMO` and `up --test` |
| `langfuse.trace.tags` | `agent:<name>`, `engine:<direct or langgraph>`, `models:local`, `speech:mlx` | worker spans only (`call_tags`); `models:` only under the local model profile, `speech:` only with `STACK_TTS_MLX=1` |
| `langfuse.trace.name` | `call` or `chat` | the creation root only (`set_call`) |

All four are in `SPAN_KEYS`, so the exporter checks each value's shape and withholds one that does not fit. A value of the wrong shape in the env is left out at the source (`trace_labels`). The release and environment also reach the Builder chat's spans, and the collector keeps them (`COLLECTOR_SPAN_KEYS`).

![Trace join: call-state stores the root span ids, passes a traceparent in the dispatch metadata, the worker adopts it, and worker spans and call route spans leave through one masking exporter to Langfuse](../diagrams/tracing-join.svg)

Look for: call-state and the worker both end in one masked exporter, and both hang under the stored trace.

## One span per caller turn

The worker gives each caller turn one span, `turn N: <class>`, under LiveKit's `agent_session` (`synapse/workers/turn_trace.py`). It starts when the caller stops speaking. Its children are the turn's stages at their real start and end times, so Langfuse's timeline shows where each second went. Turn 0 holds what came before the first caller line.

```
turn 3: handoff             index, class, latency.*, summary, eot.ceiling_hit
  eot_wait                  caller stop to turn commit: eot.probability, eot.threshold, eot.ceiling_hit, eot.delay_s, eot.source
  stt                       caller stop to final transcript
  turn_hook                 the hook (human.turn_hook)
    guard                   the screen and slot masking: flagged
    http record, http turn  call-state and memory requests made in the hook
  llm                       one per model request: first_token_s, total_s, tokens
  output_check              clause (sent early), held (an announcement), dropped (at a transfer or end_call)
  handoff                   transfer tool start to the new agent's first speech: synapse.handoff.from, .to
    tool transfer, http handoff, http joined, playout (the old agent's speech while the tool waited)
  playout                   one per line spoken: line (a fixed line's id), interrupted, answer
  tool <name>, tts, knowledge
```

| Class | When |
|---|---|
| `opening` | turn 0 |
| `handoff` | an agent switch or a `transfer` call |
| `knowledge` | a knowledge search |
| `tool` | any other tool run |
| `no_tool` | none of these |

The turn span carries `synapse.turn.latency.*`: `e2e_server`, `eot`, `stt`, `turn_hook`, `llm1`, `llm2`, `tts_ttfb`, `tool`, and on a hand-off `handoff_span`, `transfer_line_gap`, `new_agent_gap`. These are the numbers `scripts/perf/traces.py` reports. A turn with a filler line also carries `filler_silence`: the longest silence after a filler, from its end to the next line's start. It reads them from the turn span and falls back to the old `agent_turn` shape for older calls. `synapse.turn.summary` is one line built from ids and numbers, for example `knowledge front_door e2e 1.84 eot 2.50 ceiling llm1 0.44`.

`eot.ceiling_hit` is true when the turn detector scored the caller below its threshold. LiveKit then waits its maximum delay (`SPEECH_ENDPOINT_MAX`). Every key sits under `synapse.turn.` and must fit its shape in `TURN_KEYS`. No transcript, tool argument or tool result goes on these spans.

Recording a stage costs microseconds: a clock read and a tuple append. The spans are built when the turn closes (the next caller line or the session's end), on the same loop one pass later: about 0.3 ms for a turn of 16 spans. Each span keeps the agent and prompt pin of the stage it records, not the job's agent at build time. The hand-off span still counts `synapse.moments{handoff}`. The same latencies also go to Grafana as `synapse.turn.stage` and `synapse.turns`, by agent, class and end of turn decision, never an id (85 to 130 us a turn of 12 values; see `docs/ops/observability.md`). LiveKit's own `user_turn`, `agent_turn`, `llm_request` and `tts_request` stay where LiveKit puts them; their parent cannot be changed.

### How to read one call

Open the call's session in Langfuse and the trace under it. Read the `turn N: <class>` rows in order: the summary says what kind of turn it was and where its time went. Open a slow turn to see its waterfall: a long `eot_wait` with `ceiling_hit` means the detector held the caller; a long `turn_hook` shows which `http` call it waited on; a hand-off shows the transfer tool, the call-state hops and the old agent's speech inside `handoff`. For p50 and p90 per stage across calls, group observation latency by name (`eot_wait`, `llm`, `tts`, `turn_hook`, `handoff`). Not yet checked on the live Langfuse (events_only mode): that its latency views and a metadata filter on `synapse.turn.eot.ceiling_hit` work on these spans.

## The traceparent across services

Call-state builds a W3C `traceparent` from the stored ids and puts it in the worker's dispatch metadata (`app.py:2322`, `:2323`). The worker accepts it only when it matches the strict pattern, and it keeps its flag (`synapse/workers/common.py:1282`, `:1293`). Call-state sends `-01` only for an exported root; an unsampled parent would make `UNDER_CALL` drop the whole job, as in `memory.extract`. `adopt_call_trace` then makes it the current context (`common.py:1296`).

Other services pass the header on. `inject_headers` writes the current context into a request's headers, unless its span is unsampled: a call request's scratch span is never exported, so a link to it would dangle (`tracing.py:700`). It is used by the console, the control client, the memory service and the worker's HTTP client (`synapse/console/callstate_client.py:137`, `synapse/control/client.py:33`, `synapse/memory/app.py:50`, `synapse/workers/common.py:102`). The console continues an incoming `traceparent` for its upstream calls (`synapse/console/calls_api.py:391`).

The observer gets no request from a call. Each `/staff/events` item names its call's stored root span (`trace_span`, `synapse/callstate/feed.py`), and the observer's spans hang on it (`carrier_of`, `synapse/control/service.py`). A call with no stored root gives no parent, never a made-up span id, and the observer then exports nothing for that line.

An incoming `traceparent` is never trusted as a parent on a service route. `_TraceRequests` turns a valid header into a link (`tracing.py:924`). Only a call that call-state's `POST /calls` created is a fresh root: it starts the call's trace (`tracing.py:949`). The handler runs on a sampled span that is never exported itself. At the end, a copy with the same ids exports only if a call is stored with those ids, or if those ids went out in a dispatch's `traceparent` (`tracing.py:999`, `root_handed_out` at `tracing.py:878`). A failed dispatch may still have reached a worker, which hangs its spans on that span, so it exports though the row is removed. Known case: the mark is set before the dispatch call runs, so a dispatch that never left (connection refused) also exports its creation span. That span names the call id, so it is not dangling. A timeout cannot tell sent from not sent, so no narrower signal is used. A refused creation (origin, rate limit, a line nobody serves) is not a call and exports nothing. The `http.server.request.duration` metric still counts it by status, and the audit log keeps the reason. Every other call request runs on an unexported scratch span until the handler says whether it carried a valid credential for that call (`tracing.py:950`). Every exported span belongs to a call or a chat:

- Call-state finds the call's root from its own store (`tracing.py:737`, `:960`). The request exports under that root once the caller or worker credential check marked it `CALL_AUTHED`.
- Memory keeps no trace. Its credential check asks call-state's `/calls/{id}/state`, which answers with the call's `traceparent` (`app.py:3193`). `join_call` then marks the request and sets its root (`tracing.py:860`, `synapse/memory/app.py:255`). A saved transcript's extract job keeps that `traceparent`. `/jobs/claim` returns it, and the `memory.extract` span hangs on it (`synapse/memory/extract.py`). A job saved before the column existed has none and exports no span.
- Knowledge and the MCP server trace routes that carry no call id in the path (`trace_requests(..., paths=...)`). Knowledge traces `/search`, MCP traces `/mcp`. Such a request exports only after its handler calls `join_call`, which takes the call id and the root from call-state's answer. Knowledge joins on call-state's `/state` answer. MCP joins on the `traceparent` in call-state's `tool-check` grant. A refused credential, an unknown call or a refused tool check exports nothing, so a search or a tool hop never exists apart from a call.
- Coverage note: a relayed bank action (`relay` in `mcpserver/app.py`) asks no tool check, so the MCP server joins nothing for it, and the action body goes back to the model, so it carries no `traceparent`. A refused tool check joins nothing at MCP, and call-state does not export it either (`tool_check` sets no `CALL_AUTHED`). Neither is a dangling trace. The worker's `tool.call` moment and the audit record are the trace of a refusal.
- The studio opens no spans. A Builder chat turn is an `assistant.turn` root in studio-assistant (`AssistantWorker.run_once`). Its session id is the chat id (`langfuse.session.id` and `gen_ai.conversation.id`), and it ends with `synapse.outcome` set to the turn's status. No exception text goes on it.
  - Each model call in the turn is an ended `llm_request` generation under it (`tracing.generation_sink`, a usage sink). It carries the model and token counts, never a message, prompt or tool argument. The call runs in `_timed`'s thread, whose copied context keeps the turn as parent.
  - The worker holds no Langfuse key. `tracing.collector_provider` sends its spans to `otel-collector`'s traces receiver on 4319 (`OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`), with the bearer token read from `OTEL_TRACES_TOKEN_FILE`. The collector forwards them to Langfuse with the key pair it alone holds (`deploy/otel/collector.yaml`). So Builder traces exist only with telemetry on (`stack.sh otel`).
  - Only a span named `assistant.turn` may start a trace there (`_OnlyRoot` sampler). An eval or improve run in the same process, a moment from `emit_span` or a usage event outside a turn exports nothing (`tests/test_studio_assistant_tracing.py`).
  - The collector drops any span that is not studio-assistant's `assistant.turn` or `llm_request`, drops span events, keeps only the attributes in `COLLECTOR_SPAN_KEYS`, and deletes a kept string that does not fit its shape in `COLLECTOR_SPAN_SHAPES`. It then adds the span's input and output. 4318, the metrics and logs hop, takes no spans.
  - `Studio.post` sends the turn's `traceparent` to the studio, which opens no span for it.
- `knowledge` and `mcp` never call `use_moments`, so a span emitted outside a request exports nothing there (a test pins it).
- CRM and delivery are mock backends with no PKI identity and open no Langfuse spans. The MCP span covers the tool hop, and MCP already forwards `traceparent` to them.
- A staff read (`GET`, such as the console's call view) exports no request span, so it adds no second trace to the call's session. A staff action (any other method) that passed the staff token check exports as a root linked to the call's root (D2, `_TraceRequests._export`). Moments from either still hang on the call's root.
- Any other request exports nothing: no credential, a refused one, another call's, an unknown or malformed call id.

![Export decision: a creation request exports when the call was stored or its ids went out; other requests need a stored root and then a credential, and export under the root, as a linked staff root, or not at all](../diagrams/tracing-export.svg)

Look for: the stored root is only a candidate parent. The auth check decides (`tracing.py:1012`).

While the handler runs, the unexported span already sits under the call's trace. Log lines written inside a call route therefore carry the call's trace id. That span is only a carrier of ids: it is never the parent of an exported span. It is recorded but not sampled (`tracing.py:893`), so a metric recorded inside the route, such as an outgoing HTTP call, gets no exemplar pointing at it. A creation request's span is sampled but exports only if the request made a call, known at its end. The exemplar filter (`_ExportedSpans` in `synapse/otel.py`) skips it too, so no exemplar names a span Langfuse never gets.

- `emit_span` inside a call route exports only once the request is authenticated for that call. That is `CALL_AUTHED` from the caller or worker credential check, or `STAFF_AUTHED` from the staff token check (`staff_auth.py`). The span then hangs on the call's root span (`tracing.py:766`).
- Before that check, or for another call's id, `emit_span` exports nothing. The rule is in `emit_span` itself, so a future handler cannot break it by emitting too early. A move for another call inside a call route is dropped, not exported under the wrong trace.
- Outside any call request, call-state's moments (the escalation tick, a staff queue route) hang on their call's stored root, looked up by call id (`tracing.py:787`). No call id or no stored root: nothing is exported.
- Staff-route escalation moves join the call's trace only when the staff token check set the marker. Every `/staff/calls/{id}` route runs that check as a dependency before its handler.
- An old row has a trace id but no valid root span id (stored before span ids were kept). The root id is made before the handler runs. At the end of a request marked `CALL_AUTHED`, call-state takes the app lock, checks that the row still holds the value read at the start, exports the request as the call's root with that id, and only then stores the id (`app.py:2353`, `tracing.py:1015`). No reader sees the id before its root has left. A busy lock (bounded wait) or another request that adopted first: the request exports nothing, so a call never gets a second root. If the root export raises, nothing is stored and the next authenticated request adopts. The root id comes from the trace id (the first 8 bytes of `sha256("synapse-root:" + trace_id)`), so every adopter makes the same id. If the row write fails after the export, it is tried once more. If that fails too, a live call's cache keeps the id (its next save writes the row) and an ended call's id is kept in process, so the next request hangs on it and nothing exports again. Langfuse does not merge two exports of one span id: a live check on 2026-12-14 (Langfuse v4) kept both as separate observations, and the later one started after the root's child. So a crash or restart between the export and the write still leaves a second root observation with the same id. A write that changes no row means another writer took it: it is logged as an error and the row's value stands. The export under the app lock is only an enqueue on the batch processor, never a network call. Until a root is kept, staff requests and off-request moments for that call export nothing.
- At start, call-state adopts the root of every live old row the same way (`adopt_live_roots`, `tracing.py`). The root starts at the call's created time, so a worker redispatched for a call that was live across the deploy gets a `traceparent`. If that adoption fails, the call's next authenticated request adopts. Only then is there a known loss: a worker job dispatched before adoption, its observer lines and its `memory.extract` export nothing. Their cost stays in the usage ledger and the logs. An ended old row is never redispatched.
- Legacy second root: the earlier code exported an old row's creation span under an id it never stored. The adopted root is therefore a second top-level span in those traces. It cannot be fixed, and it goes away with the old rows.
- A moment that hangs on a root exported only at the request's end (a created call, an old row's adoption) waits for it. It exports after the root, or not at all (`tracing.py:824`, `:845`).
- Tradeoff: an unauthenticated request for a known call logs the call's trace id, though nothing of that request is exported. A request for an unknown call logs no trace id.
- Known case: a creation that named its call (`set_call`) and is then refused without its ids going out logs a trace id that never exports.

The exported request span's context is left in the ASGI scope under `REQUEST_CONTEXT`. The operator path uses it as the exemplar of the request metric (see below).

## What is masked before export

`MaskingExporter` is the last step before Langfuse (`tracing.py:565`). It copies each span and runs every attribute and event through `_mask` (`tracing.py:478`, `:584`). The rules are default-deny:

- `SPAN_KEYS` (exact keys, each with one allowed value shape) pass only when the value fits (`tracing.py:190`, `:238`).
- `synapse.turn.*` keys pass only with a number or a closed value (`tracing.py:172`).
- `PLAIN_KEYS` and `PLAIN_PREFIXES` pass as written: ids, counts, model names (`tracing.py:137`).
- Any other string goes through `mask_text`: secrets, the mask library, keypad runs, card numbers, last four, digit words (`tracing.py:111`).
- Exception text, status text and transcript attributes count as content (`tracing.py:70`, `:249`).
- A tool result passes only when its tool is `public`; a studio tool shows only its public fields (`tracing.py:291`, `:310`).
- A PIN said in pieces across spans of one call is masked piece by piece (`tracing.py:454`).

### Caller identity

`mask_text` also masks caller names and contact details, on export only (`synapse/guard/identity.py`, `tracing.py:221`). Speech and the call-state transcript do not change. Each kind has one fixed token, whatever the length: `[name]`, `[phone]`, `[email]`, `[postcode]`, `[dob]`, `[address]`.

- **Known identity.** Each process keeps the identity strings a call holds (`note_call_identity`, `tracing.py:183`). Call-state adds the verified customer's name and registered contact at keypad, voice and chat verification, and again for live calls at start. Call-state hands that identity to the worker process on a response header of the worker's own call-state requests (`X-Synapse-Export-Identity`, base64 JSON). Only the worker's export map reads it: the record body, the prompt and the chat context never hold it, and a header that does not read marks the call so its content is withheld. The worker also adds the identity fields of each tool result the model is given (`screened_result`, `note_result_identity`). A bare `name` key counts only at the top of a tool result (the record itself, as the CRM profile returns it) or under `customer`, `caller`, `holder`, `account_holder`, `person` or `user`; a card's, merchant's, product's or payee's name does not. A name caught after a cue in the caller's own words (a transcript key, or a message whose role is user) joins the call's set, so later bare mentions mask too. A call learns at most 16 names. The bank's own words (Synapse, Bank, every word of the product list in `synapse/knowledge/search_aliases.json`) are never a name after a cue.
- **Matching.** On text normalised as the keypad rule reads it (NFKC, no zero-width or other format characters), case-insensitive, on token edges. Joined and plural forms count (`JaneSmith`, `the Smiths`). A phone matches in any spacing, with `+44`, `0044`, `(0)` or `0` in front. Name parts of 3 letters or more mask alone. A shorter part, or a common word such as `Demo`, masks only next to another part. An initial masks only next to a part. Values exported as written (labels, event names, participant ids) lose known strings only; session ids and model names pass untouched.
- **Patterns.** Name cues: `my name is`, `the name's`, `this is`, `it is`, `I am`, `call me`, `calling from`, `X speaking`, `Mr`/`Mrs`/`Dr`. Then email (also spoken), UK and international phones, UK postcodes, dates of birth (after a cue, or a full date in 1900 to 2019), and street addresses.
- **Fail closed.** If a call's identity cannot be read, its content values are withheld, and what it knew still masks. Both processes drop a call's identity 30 s after it ends (`END_GRACE_S`, for spans still queued). Each process keeps 256 calls, the least recently read dropped; a dropped call's content is withheld from then on, never exported as an unknown call's. If the mask raises, the value is withheld (spans) or `[withheld]` (logs).
- **Off switch.** `SYNAPSE_TRACE_MASK_IDENTITY=0` turns it off. Each service then logs a WARNING at start and once per call.

Residual: there is no name detector. An unknown name said with no cue stays readable, as do names in the knowledge, memory and mcp exporters, which hold no identity of their own (they use the patterns). A place or brand after a weak cue ("this is London") is masked as a name. The measurement is `tests/test_trace_identity.py` over `tests/fixtures/identity_lines.json`.

If masking fails on one value, that value becomes `[content withheld]` and the batch still goes (`tracing.py:472`).

Langfuse shows an input and an output for every span. A side with content attributes comes from them. `_with_io` fills the other side with a short JSON summary of masked attributes and the status (`tracing.py:544`). The studio-assistant provider skips this step (`io=False`), and the collector builds both (`transform/span_io` in `deploy/otel/collector.yaml`).

Langfuse prices any span that has a model. Only `llm_request` keeps the model and token usage (`tracing.py:499`, `:588`). A model that costs nothing locally gets a zero cost row (`tracing.py:500`, `:591`).

## Moment spans

`emit_span` writes a short span for one moment, such as an escalation move or a filler (`tracing.py:766`). A hand-off is a stage of its caller turn (see above). It keeps only `SPAN_KEYS` with a valid shape, and never raises (`tracing.py:791`, `:801`). It needs `use_moments(provider)` called in the process, or it is a no-op (`tracing.py:718`). Call-state and the worker do (`synapse/callstate/app.py:1280`, `synapse/workers/common.py:1358`).

Two moments show what ran inside a turn. Call-state writes one `flow.node` per graph node (`app.py:1604`). The worker writes one `tool.call` per tool call, and marks connector tools with `synapse.tool.kind` (`synapse/workers/mcp_tools.py:420`, `connector_tools.py:175`, `base.py:270`).

## The operator path is built but not enabled

`synapse/otel.py` sends metrics and logs over OTLP to an `otel-collector`, with a Prometheus scrape endpoint for metrics (`deploy/otel/collector.yaml`). It sends no spans: Langfuse is the only trace store, so a request has one trace id. The one span path through the collector is studio-assistant's Builder chat, forwarded to Langfuse (see above). It is off by default. `setup` returns `None` when `OTEL_EXPORTER_OTLP_ENDPOINT` is empty (`otel.py:299`). `deploy/compose.otel.yaml` sets that variable only under `STACK_OTEL=1` (the `STACK_OTEL_ENDPOINT` export in `scripts/stack.sh`).

The three images (`otel-collector`, `prometheus`, `grafana`) are approved in `deploy/manifest.toml` and run only under the compose profile `otel`. The collector exposes a scrape endpoint (`deploy/otel/collector.yaml`) that the `prometheus` service reads.

This path has its own allow-list: a metric label not in `METRIC_KEYS` or `DOMAIN_KEYS` is dropped, not masked. Logs keep only a masked, cut format string for `synapse` and `uvicorn.error` loggers. A log line carries the trace and span ids of the current Langfuse span only when that trace reaches Langfuse (`synapse/logtrace.py`, `exported_trace`). Inside a call request the `UNEXPORTED` flag decides: the request's scratch span is unsampled but lies in the call's trace. Elsewhere the sampled bit decides: a span `UNDER_CALL` drops is valid but unsampled. Otherwise `MaskLogs` sends the record with no ids.

`http.server.request.duration` is recorded after the request ends, outside any span. It takes its exemplar from the Langfuse request span that `_TraceRequests` left in `scope[REQUEST_CONTEXT]`. On a call-state call route that joined the call's trace, the exemplar is the call's trace id. A route with no request span (health probes, non-call routes) records no exemplar.

## Usage events

Every model request emits one `UsageEvent`: counts, ids, names and cost in micro-dollars, never text (`synapse/usage.py:120`). `emit` writes it to the log, any added sink, and the durable ledger (`usage.py:177`). A failing sink is logged and swallowed. The ledger is a SQLite file `USAGE_DB` (`synapse/usage_store.py:1`, `deploy/compose.yaml:119`). A live request never waits on the file. A background thread writes the events (`usage_store.py:5`).

The scope in `usage.py:103` supplies `call_id`, so a call's total cost is the sum of its events by id.

## Checking a call is complete

`scripts/check_trace_completeness.py CALL_ID` reads Langfuse (GET only) and reports `MISSING` for each expected span name. The default names are `agent_session`, `llm_request`, `handoff`, `turn.cost`, `tool.call`, `flow.transition` and `escalation.move` (`scripts/check_trace_completeness.py:17`). A call that never escalated needs `--names`.

## Not covered

- Where each span name is opened inside LiveKit's agent session. Only the exporter and the call-state side were read.
- The Langfuse server setup (compose services, keys). See [2-certs-and-secrets.md](../2-certs-and-secrets.md).

## Entry points

| Symbol | File:line | What it does |
|---|---|---|
| `make_provider` | `synapse/tracing.py:623` | Langfuse OTLP provider with the masking exporter, or `None` |
| `collector_provider` | `synapse/tracing.py:656` | studio-assistant's provider: spans to the collector's token-gated traces receiver, no Langfuse key; only `assistant.turn` starts a trace |
| `generation_sink` | `synapse/tracing.py:805` | A model call inside a Builder turn as a generation span: model and counts only |
| `CallSpanProcessor` | `synapse/tracing.py:82` | Stamp call id and agent on each span |
| `MaskingExporter` | `synapse/tracing.py:565` | Mask every span before export |
| `trace_requests` | `synapse/tracing.py:1090` | Add the request-span middleware |
| `inject_headers` | `synapse/tracing.py:700` | Write `traceparent` into outgoing headers |
| `emit_span` | `synapse/tracing.py:766` | One safe moment span |
| `TurnTrace` | `synapse/workers/turn_trace.py` | One span per caller turn, its stages as children |
| `adopt_call_trace` | `synapse/workers/common.py:1296` | Worker joins the call's trace |
| `setup` | `synapse/otel.py:289` | Start the operator path (metrics and logs), if configured |
| `emit` | `synapse/usage.py:177` | Send one usage event to log, sinks and ledger |

## Which sinks use the call's policy words

The transcript store, the answer record and the trace exporter mask with the policy pinned for the call (a policy that does not compile logs an error and uses the default words). Four places still use the default words:

- spans that end before the first policy is remembered for the call
- the OTel log masker (`synapse/otel.py`)
- the call-state and knowledge exporters
- a live tightening of the policy, which call-state ignores (the worker and the trace exporter follow it)
