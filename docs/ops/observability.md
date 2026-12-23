# Observability runbook: OpenTelemetry endpoints and masking

With telemetry on, every Synapse service sends metrics and logs to `otel-collector`. It is off by default. This path is for operators and on-call tools. Spans go to Langfuse only, the one trace store, with its own masking. The collector forwards one kind of span there: studio-assistant's Builder chat turns.

## Start it

`otel-collector`, `prometheus` and `grafana` sit behind the compose profile `otel`. The services' collector address lives in `deploy/compose.otel.yaml`. `scripts/stack.sh up` layers neither, so by default nothing exports.

1. `STACK_OTEL=1 scripts/setup.sh` pulls the three images by digest (`deploy/manifest.toml`, all `approved = true`). Without `STACK_OTEL=1`, `setup.sh` and `stack.sh up` neither pull nor require them (`verify_manifest.py refs`); `approved` and `files` always check all three.
2. `scripts/stack.sh otel` runs `up` with `STACK_OTEL=1`: it layers the overlay and profile, starts the three services and recreates the app services with the collector's address. A caller's `COMPOSE_PROFILES` is ignored: only `STACK_OTEL=1` turns the profile on.
3. Keep `STACK_OTEL=1` on later `up` and `recreate` calls. Without it the services are recreated with telemetry off.

Spans go to Langfuse only. Prometheus keeps 15 days or 1 GB of metrics in the volume `prometheus_data`.

## Builder chat traces and the Langfuse key

studio-assistant runs model-chosen tool calls, so it holds no Langfuse key (owner ruling 2026-12-14). It sends its `assistant.turn` spans to the collector's traces receiver on 4319, with a bearer token. The collector holds the project key pair and forwards them to Langfuse. With telemetry off there are no Builder traces.

- **Key custody.** The public key is the env value `LANGFUSE_PUBLIC_KEY`. The secret is the compose secret `langfuse_secret_key`, read from `/run/secrets/langfuse_secret_key` by the `basicauth/langfuse` extension, never an env value.
- **Token custody.** The traces token is `.secrets/otel/traces_token`: `stack.sh ensure-secrets` makes it (`SECRET_FILES`, mode 600 in a 700 folder), never prints it and never overwrites it. It is the compose secret `otel_traces_token`, mounted into `otel-collector` (the `bearertokenauth/builder` extension reads the file) and, only with telemetry on, into `studio-assistant` (`OTEL_TRACES_TOKEN_FILE`, read by `tracing.collector_provider`). No env value carries it. A set traces endpoint with no readable token stops the assistant's tracing setup.
- **Spans enter only on 4319.** 4318 takes metrics and logs from every container on offline and has no traces pipeline, so a span posted there is refused. The traces receiver on 4319 answers 401 without the token.
- **Rotate the token.** `synapse rotate otel-traces-token --yes` writes a new file and recreates nothing. Then recreate both holders with telemetry on, as it prints: `STACK_OTEL=1 scripts/stack.sh recreate otel-collector studio-assistant`, plus the stack's other overlays.
- **Only Builder turns pass.** `filter/builder_turns` drops any span not from `studio-assistant`, any span not named `assistant.turn` or `llm_request`, and every span event. `transform/span_keys` keeps the attributes in `synapse/tracing.py` `COLLECTOR_SPAN_KEYS` and the resource's `service.name`. It then deletes a kept string that does not fit its shape in `COLLECTOR_SPAN_SHAPES`: the studio chat id, a model id, a turn or generation outcome, `chat`, `generation` and the zero cost. Both use `error_mode: propagate`, so a condition that errors fails the batch.
- **mTLS.** Under `STACK_MTLS=1` the collector reaches `langfuse-tls` on 3443 with its own client identity, `otel-collector`. The three `LANGFUSE_TLS_*_FILE` paths are set only there. The span hop into the collector (4319) stays plain on the internal offline network, as for metrics.
- **Limit.** The token holder can still send spans that pass the filter and the shapes: a forged turn, model or token count inside a real chat id. Only `studio-assistant` and the collector hold the token. Neither path reads Langfuse.


## Endpoints

| What | Where | Notes |
|---|---|---|
| OTLP in | `http://otel-collector:4318` (offline network) | Metrics and logs; HTTP only; not published |
| OTLP traces in | `http://otel-collector:4319/v1/traces` (offline network) | studio-assistant's spans only; bearer token required; HTTP only; not published |
| Prometheus scrape | `http://otel-collector:8889/metrics` (internal networks; not published) | `job` is the service name, `instance` the process |
| Grafana | `http://127.0.0.1:3301`, or `https://127.0.0.1:3301` under `STACK_MTLS=1` (the `grafana-tls` sidecar, identity `grafana`, server-only TLS) | User `admin`; the password is the file `.secrets/grafana/admin_password`, made by `stack.sh ensure-secrets`. Grafana reads it once, when `grafana_data` is first created. A new file changes nothing and `synapse rotate` refuses it: reset the password with `grafana cli admin reset-admin-password`, or remove the `grafana_data` volume. Prometheus is not published |
| Logs | `results/stack/otel/synapse.jsonl` | OTLP JSON, one batch per line; 5 files of 32 MB |

Service names match compose: `agent`, `callstate`, `console`, `memory`, `knowledge`, `studio`, `studio-assistant`, `observer`, `mcp`, `crm`, `delivery`. `tts` and Whisper (`stt`) run outside the app image and show up as the agent's client calls (`server.address` `tts` or `host.containers.internal`).

## Signals

- `http.server.request.duration`: method, route template, status, `error.type`.
- `http.client.request.duration`: method, `server.address`, `server.port`, status, `error.type`.
- `process.cpu.time`, `process.memory.usage`, `process.thread.count`, `cpython.gc.collections`.
- `gen_ai.client.token.usage`, `gen_ai.client.operation.duration`: model, operation, provider, token type (`input`, `output`, `cache_read`, `cache_creation`; token metric only) and `synapse.role` (token metric only, SDK calls only, not livekit's voice points; the duration keeps the semconv attributes it had). `input` is the total input. `cache_read` and `cache_creation` are subsets of it, so a dashboard must not add them to `input`.
- `lk.agents.*`: livekit's turn latency and usage counters (agent only).
- `synapse.moments`: every moment span built, by moment name and a few enum labels. A moment dropped before a span is built (its call has no stored root) is not a moment and is not counted. The exemplar opens the span in Langfuse and is set only when the span was exported, so with Langfuse off the count stays right and has no exemplar.
- `synapse.call.events`: calls, by `synapse.call.event` (`started`, `ended`). An ended call also has `synapse.outcome`.
- `synapse.call.duration`: seconds from call creation to end, by `synapse.outcome`.
- `synapse.call.faults`: fault handoffs started, at most one per call. No labels.
- `synapse.tool.duration`: tool call seconds, by `gen_ai.tool.name` and `synapse.tool.outcome`.
- `synapse.observer.readings`: observer readings, by observer, value, agent and prompt version.
- `synapse.cost`: model spend in micro USD, by `synapse.role` and model.
- `synapse.budget.refusals`: one count per refused or would-refuse request and budget, by the budget's config name (`synapse.budget.kind`), with `shadow` as outcome when the budget only logs. A LIVE request counts every budget that is over its cap, so two overlapping budgets give two counts for one request. A ledger reservation (non-LIVE) counts every budget that would pass its cap, in enforce and shadow alike. A ledger that cannot be used (no store, a sqlite error, an unknown LIVE status) counts once under kind `unavailable`, which no budget may be named: it reads as an outage, not as budget exhaustion.
- `synapse.escalation.to_human`: new escalations to a person by trigger, including a supervisor taking a call from the AI (`supervisor_flag`). A move of an open escalation is not counted.
- `synapse.turns`: caller turns, by agent (`gen_ai.agent.name`), `synapse.turn.class` (`opening`, `no_tool`, `tool`, `knowledge`, `handoff`) and `synapse.turn.eot` (`fast`, `held`, `silence`; none on a typed line). Counted when the turn closes.
- `synapse.turn.stage`: seconds per turn stage, by `synapse.turn.stage`: `e2e` (dead air: caller stop to first answer audio), `eot`, `stt`, `turn_hook`, `llm1`, `llm2`, `tts_ttfb`, `tool`, `filler_silence` (the longest silence after a filler line, from its end to the next line's start), and the hand-off stages `handoff_span`, `handoff_switch`, `handoff_callstate`, `transfer_line_gap`, `new_agent_gap`. The agent is on every stage but the hand-off ones, which carry `synapse.handoff.from` and `.to` instead. `e2e` also carries class and eot, `eot` carries eot. Buckets 0.05 s to 10 s with edges at 2, 2.5 and 4 (`TURN_BUCKETS`). About 7 to 11 us a value, built with the turn spans one loop pass after the close.
- `synapse.call.longest_dead_air`: one call's longest `e2e`, once at the session's end. No labels.
- `synapse.calls.active`, `synapse.calls.capacity`: call-state's live calls and `MAX_CONCURRENT_CALLS`, as gauges. No labels.
- `synapse.callstate.lock_wait`: seconds an acquire of call-state's one app lock waited, only when it had to wait (`WaitTimedRLock` in `synapse/callstate/timedlock.py`). Labels `synapse.lock.site` and `synapse.lock.outcome`. More in [Call-state lock metrics](#call-state-lock-metrics).
- `synapse.assistant.turns`: Builder assistant turns by `synapse.assistant.status` (`said`, `limit`, `unavailable`, `ended`). One count per claimed turn at `run_once`. A turn that raises counts as `unavailable`.
- `synapse.assistant.counted_tokens`: histogram of the tokens one turn counted against the caps (`counted_tokens`, see `docs/tech/build.md`). No labels. A turn that made no model call adds no sample. A turn that raises after a paid call records what it had charged.
- `synapse.assistant.tool_rounds`: histogram of the tool calls one turn made (`TurnResult.tool_calls`; buckets 0 to 16). No labels. A said turn with no tool call records 0. A turn that made no model call, or was refused before it ran, adds no sample. A turn that raises after a paid call records the rounds it made so far.
- `synapse.assistant.cap_hits`: a turn ended by a cap, by `synapse.cap`, which is the `AssistantLimits` field name (`session_turns`, `session_tokens`, `daily_tokens_per_admin`, `turn_tool_calls`, `wall_s`). The hard cap and `synapse.assistant.soft_limit` use the same names, so the two are told apart by metric name. The exemplar of every `synapse.assistant.*` turn metric is the `assistant.turn` span, and none when tracing is off.
- `synapse.assistant.say_trimmed`: a `say` the model sent over its sentence limit (3, or 2 when it asks a question), cut by code at a sentence end before it was stored. No labels.
- `synapse.knowledge.provider.requests`: one count per call to a grounding provider, by `synapse.knowledge.provider`, `synapse.knowledge.route` (the route's name, `-` when unnamed), `synapse.knowledge.outcome` (`found`, `none`, `unavailable`) and `synapse.knowledge.code` (`ok`, or the fixed reason of an unavailable call, such as `http_503`, `timeout`, `none_unjudged`, `unverified_evidence`). A cache hit counts nothing.
- `synapse.knowledge.evidence.rejected`: items of a provider's answer that failed `verify_evidence`, by `synapse.knowledge.provider` and `synapse.knowledge.code` (`text_mismatch`, `negation_in_quote`, `not_routed`, `labels`, `document_unavailable`). Counted in `log` and `enforce`, once per item per answer.
- `synapse.knowledge.provider.duration`: seconds of a call that reached the provider, by provider, route and outcome (buckets 1 ms to 10 s). A call refused before it was sent (open breaker, no time left) has no sample.
- `synapse.knowledge.provider.breaker_open`: calls skipped because the provider's breaker was open, by provider.
- `synapse.assistant.soft_limit`: the first call that takes a session or daily total past its soft limit, by `synapse.cap` (`session_tokens`, `daily_tokens_per_admin`).

Logs follow the root logger's level. The agent logs INFO. Services that set no level send WARNING and up, plus uvicorn's error lines. A log line's `trace_id` is the current Langfuse span's. On a call-state call route it is the call's trace, even for a request that was not authenticated. Such a request exports no span at all. A refused `POST /calls` (no call was made), and a request for an id that belongs to no call, have no trace Langfuse will receive: their lines say `-`.

Container logs carry the same id. Every service calls `configure_logging()` (`synapse/logsetup.py`), which prints `trace=<id>` on each line, or `trace=-` outside a span or inside one Langfuse never receives (`exported_trace` in `synapse/logtrace.py`, the same test the OTLP log records use). The console keeps JSON lines and adds a `"trace"` key. The agent worker keeps livekit's handler and adds the id to it. The `tts` image copies only `synapse/tls`, `synapse/pki` and `entry_agent.py`, so `deploy/tts/server.py` keeps its own `basicConfig` and its lines carry no trace id. The TLS sidecars use the same module on purpose: they have a 128 MB limit and cannot import `synapse.tracing`.

The request metric's exemplar is the Langfuse request span's trace id, so an exemplar opens the same trace in Langfuse. Routes with no Langfuse request span record no exemplar.

## Call-state lock metrics

Measure-first data for the one app lock (`reports/synapse-callstate-concurrency-design.md`). The site is the route template that took the lock (`POST /calls/{call_id}/partial`), or `background` outside a request or in work that outlives its request, so a label never holds a call id. Capped at 150 values, then `other`. Buckets are 1 ms to 10 s.

| Metric (Prometheus name) | Labels | Meaning |
|---|---|---|
| `synapse_callstate_lock_hold_seconds` | `synapse_lock_site` | Grant to the outermost release; the wait is not part of it. A re-entrant take counts once. Its `_count` is the take rate. The label and the sample are made after the release. |
| `synapse_callstate_lock_wait_seconds` | `synapse_lock_site`, `synapse_lock_outcome` (`got`, `timeout`) | Wait of a take that could not start at once, from the first failed try to the grant or the timeout. Contended takes are the `got` count. Free takes are `hold_count - wait_count{synapse_lock_outcome="got"}`. A `timeout` is a refused request (503 lock busy) and has no hold. |
| `synapse_callstate_gate_duration_seconds` | `synapse_gate_action` | A worker or caller gate from its start to the hand-over to the route (or to its refusal), the lock wait included. |
| `synapse_callstate_commit_seconds` | none | Postgres `COMMIT` round trip, taken under the lock. A COMMIT that fails is timed too. |
| `synapse_audit_fsync_seconds` | none | The durable part of one audit row: row fsync and head write, in every service with an audit chain. |
| `synapse_callstate_threadpool_borrowed`, `_capacity` | none | Threads in use and the limit of the default anyio pool (sync routes, `to_thread`). |
| `synapse_callstate_threads` | none | Live Python threads in call-state. |

```promql
# lock utilisation: seconds held per second, 1 means always held (all sites, then the top sites)
sum(rate(synapse_callstate_lock_hold_seconds_sum[1m]))
topk(5, sum by (synapse_lock_site) (rate(synapse_callstate_lock_hold_seconds_sum[1m])))
# lock takes per second
sum(rate(synapse_callstate_lock_hold_seconds_count[1m]))
# wait p99 (a timed-out wait included), and hold p99 by site
histogram_quantile(0.99, sum by (le) (rate(synapse_callstate_lock_wait_seconds_bucket[1m])))
histogram_quantile(0.99, sum by (le, synapse_lock_site) (rate(synapse_callstate_lock_hold_seconds_bucket[1m])))
# gate p99 by action (target under 50 ms)
histogram_quantile(0.99, sum by (le, synapse_gate_action) (rate(synapse_callstate_gate_duration_seconds_bucket[1m])))
# pool saturation: 1 means every pool thread is busy
synapse_callstate_threadpool_borrowed / synapse_callstate_threadpool_capacity
```

Read them together. Utilisation near 1 before gate p99 collapses points at the lock. Gate p99 collapsing with utilisation under 0.5 and a small wait p99 points at the pool, the audit fsync or the commit. A site with a high hold sum is the holder. Cost: about one `observe` per take (`tests/test_callstate_lock_metrics.py`).

## Dashboards and alerts

Dashboards and rules are files (`deploy/grafana/`, `deploy/prometheus/`). The UI cannot edit or delete them. An exemplar dot on a panel opens that trace in Langfuse by trace id. Moments are all counted, but an exemplar exists only where the span was exported.

| Dashboard | Shows |
|---|---|
| `synapse-platform-health` | Firing alerts, processes reporting, request rate, 5xx share and p95 by service and route, upstream client errors, memory, threads, CPU, points the collector refused or failed to export |
| `synapse-calls-and-flows` | Calls started and ended by outcome, call duration, livekit turn latency, moments by name, flow node status, handoffs, tool count, failures and p95 |
| `synapse-builder-assistant` | Builder turns by status, counted tokens per turn, cache read share, cap hits, soft limits, model latency, tool rounds per turn. Its alerts sit in their own file, `rules.assistant.yml` |
| `synapse-guardrails-and-humans` | Guard verdicts, refused tools by reason, escalations by trigger, call faults, observer readings |
| `synapse-cost` | Cost by role and model, budget refusals by kind, tokens by type and role |
| `synapse-certificates` | Time left per identity: CA red under 7 days and orange under 30, server and client red under 8 hours |
| `synapse-latency-and-throughput` | Dead air, stage and hand-off latency by agent, turn class and end of turn decision; calls, turns and tokens per minute; concurrency, call-state and agent saturation; escalations and failures. Panels below |

### Call latency and throughput panels

Grafana cannot read Langfuse spans, so the worker counts each closed turn's numbers as metrics too (`synapse/workers/turn_trace.py`, `TurnTrace._metrics`). The agent and turn class variables filter the `synapse_turn*` series only: livekit's own series carry no agent label and are recorded when a session ends.

| Row | Panel | Metric | Answers |
|---|---|---|---|
| Latency | Dead air per turn p50, p90 and p99 | `synapse_turn_stage_seconds` (stage `e2e`) | How long does a caller wait in silence? |
| Latency | Share of turns with dead air over 2 s and over 4 s | `synapse_turn_stage_seconds` (stage `e2e`) | How often does the silence get long? |
| Latency | Longest dead air per call p50 and p90 | `synapse_call_longest_dead_air_seconds` | How bad is the worst silence a caller meets? |
| Latency | Turn latency p50, p90 and p99 (livekit cross-check) | `lk_agents_turn_e2e_latency_seconds` | Does livekit's own end to end figure agree with ours? |
| Latency | Model first token p50, p90 and p99 | `synapse_turn_stage_seconds` (stage `llm1`) | How long does the model take to start answering? |
| Latency | Speech first byte, end of turn and transcript p90 (livekit) | `lk_agents_turn_end_of_turn_delay_seconds`, `lk_agents_turn_transcription_delay_seconds`, `lk_agents_turn_tts_ttfb_seconds` | Which voice step is slow? |
| Stages | Stage p90 by stage | `synapse_turn_stage_seconds` (stage `eot`, `stt`, `turn_hook`, `llm1`, `llm2`, `tts_ttfb`, `tool`) | Where does a turn's time go? |
| Stages | Stage p50 by stage | `synapse_turn_stage_seconds` (stage `eot`, `stt`, `turn_hook`, `llm1`, `llm2`, `tts_ttfb`, `tool`) | What does a typical turn spend per stage? |
| Stages | End of turn wait p50 and p90 by decision | `synapse_turn_stage_seconds` (stage `eot`) | Why did a turn wait? |
| Stages | Share of voice turns held to the end of turn ceiling | `synapse_turns_total` | How often does the detector make the caller wait the full ceiling? |
| Stages | Caller turns per interval by end of turn decision | `synapse_turns_total` | How many turns did each end of turn decision take? |
| Stages | Turn hook and tool p90 by agent | `synapse_turn_stage_seconds` (stage `turn_hook`, `tool`) | Which agent spends long in its own code? |
| Hand-off | Hand-off stages p90 | `synapse_turn_stage_seconds` (stage `handoff_span`, `handoff_switch`, `handoff_callstate`, `transfer_line_gap`, `new_agent_gap`) | Where does a hand-off's time go? |
| Hand-off | New agent answer gap p90 by agent pair | `synapse_turn_stage_seconds` (stage `new_agent_gap`) | Which hand-off keeps the caller waiting longest? |
| Hand-off | Hand-offs per interval by agent pair | `synapse_turn_stage_seconds` (stage `handoff_span`) | How many hand-offs ran between which agents? |
| Hand-off | Hand-off refusals by call-state per second | `http_server_request_duration_seconds` | Does call-state refuse hand-offs? |
| Throughput | Calls started per minute | `synapse_call_events_total` | How fast do calls arrive? |
| Throughput | Active calls and the concurrency cap | `synapse_calls_active`, `synapse_calls_capacity` | How close is the platform to its call limit? |
| Throughput | Caller turns per minute by class | `synapse_turns_total` | How much work do the agents do? |
| Throughput | Model tokens per second, input and output | `gen_ai_client_token_usage` | How much model traffic do the calls drive? |
| Throughput | Model cache read share of input | `gen_ai_client_token_usage`, `lk_agents_usage_llm_input_cached_tokens_total`, `lk_agents_usage_llm_input_tokens_total` | Is the prompt cache working? |
| Throughput | Agent job processes sending metrics | `process_memory_usage_bytes` | How many agent processes run? |
| Saturation | Call-state record read p50 and p90 | `http_server_request_duration_seconds` | Is call-state slow to answer the agents? |
| Saturation | Call-state requests per second and mean in flight | `http_server_request_duration_seconds` | How busy is call-state? |
| Saturation | Call-state CPU busy share | `process_cpu_time_seconds_total` | Is call-state short of CPU? |
| Saturation | Caller partial and speaking posts per second | `http_server_request_duration_seconds` | How much live speech traffic reaches call-state? |
| Saturation | Call-state app lock waits per second | `synapse_callstate_lock_wait_seconds` | Do requests queue on call-state's one lock? |
| Saturation | Call-state app lock wait p50, p90 and p99 | `synapse_callstate_lock_wait_seconds` | How long does a request wait for call-state's lock when it must? |
| Saturation | Call-state app lock utilisation | `synapse_callstate_lock_hold_seconds` | Is the one lock held nearly all the time? |
| Saturation | Call-state gate p99 by action | `synapse_callstate_gate_duration_seconds` | Which gate is slow, lock wait included? |
| Saturation | Call-state thread pool in use | `synapse_callstate_threadpool_borrowed`, `synapse_callstate_threadpool_capacity` | Are the sync-route threads all busy? |
| Saturation | Agent event loop blocks per interval (livekit) | `lk_agents_event_loop_blocked_duration_seconds` | Does an agent's event loop stall? |
| Reliability | Escalations to a person per interval by trigger | `synapse_escalation_to_human_total` | How often does a call go to a person, and why? |
| Reliability | Guard verdicts per interval by verdict (all moments) | `synapse_moments_total` | How often does the guard flag a caller line? |
| Reliability | Model and upstream failures per interval by server address | `http_client_request_duration_seconds` | Do model or service calls from the agents fail? |
| Reliability | Tool failures per interval by tool | `synapse_tool_duration_seconds` | Which tools fail? |
| Reliability | Call faults per interval (errors that transfer to a person) | `synapse_call_faults_total` | Did an error end the assistant's part of a call? |

Alerts show in Grafana: in the alert list (the data source has `manageAlerts: true`, read-only because Prometheus has no ruler API) and in the platform-health "Firing alerts" table. Nothing is sent: there is no notifier.

| Alert | Fires when |
|---|---|
| `ServiceAbsent` | A service that reported in the last 24 hours has sent no metrics for about 2 minutes, while the collector is scraped. Its series expire 1 minute after the last export, then the rule waits 1 minute. Stopping a service on purpose keeps the alert until the service is back or 24 hours pass |
| `CollectorDown` | Prometheus cannot scrape the collector for 2 minutes |
| `HttpServerErrorShare` | 5xx above 5% of a service's requests for 5 minutes (at least 20 requests) |
| `ToolErrorShare` | Tool failures (`error`, `unavailable`, `unknown`) above 10% for 10 minutes (at least 10 calls) |
| `CallFaults` | Any call fault in 15 minutes |
| `AssistantCapHits` | Any Builder cap hit in 1 hour (`rules.assistant.yml`) |
| `BuilderCacheReadShareLow` | Builder cache read share under 20% over 1 hour, with traffic (`rules.assistant.yml`) |
| `CertCaExpiring`, `CertCaExpiringSoon` | CA under 30 days (warning), under 7 days (critical, and the warning stops). One alert for the CA, not one per service |
| `CertLeafNotRenewed` | A server or client certificate under 8 hours left: the renewer missed. A leaf lives 24 hours, so a days rule would always fire |

**No-data policy.** Only `ServiceAbsent` and `CollectorDown` fire on missing data, and `ServiceAbsent` ignores a service never seen in the last 24 hours. Every ratio rule has a traffic floor, so an idle system stays quiet. A certificate rule stays silent when its series is missing, because only mTLS runs emit it. A stopped service shows as `ServiceAbsent`.

**Certificates without a series.** `synapse.cert.expiry` comes from `otel.setup`, so only a process that sends metrics reports its leaf: the services in `compose.otel.yaml` and the mcp-apps services. The other holders of a live leaf cannot run it: the TLS proxies must not import `synapse.tracing` (128 MB limit), which `synapse.otel` imports, the collector is a Go binary, the `tts` image carries only `synapse/tls` and `synapse/pki`, and the rest run no Synapse code. So the Certificates dashboard and `CertLeafNotRenewed` cannot see them: the TLS proxies `livekit-tls`, `langfuse-tls` and `grafana-tls` (leaf `grafana-server`), `otel-collector` (leaf `otel-collector-client`, a Go binary), `tts`, Langfuse and its stores (`langfuse-*`), `callstate-postgres` and the demo `customer`. `synapse doctor pki.leaves` checks every leaf on disk, these included.

**Counting across processes.** Each process pushes its own series (`instance` is its `service.instance.id`), and a livekit job process serves one call. Most worker series are born inside a window, and `increase()` drops a series' first sample, so a call's single fault would never show. Rules and panels count a window as each series' last value minus its value before the window, or its whole value when it was born in the window:

```promql
last_over_time(x[w]) - last_over_time(x[10m] offset w) or last_over_time(x[w])
```

Rules look back `24h` for the baseline, so a scrape gap shorter than a day counts nothing twice. Panels look back `10m`, which is cheaper at every step: after a gap longer than 10 minutes a panel shows one spike of each series' whole count. `http_server_*` and `process_*` keep `rate()`: they come from long-lived processes. No panel groups by `instance`.

**Latency buckets.** livekit's turn and model latencies and `synapse.tool.duration` bring no buckets, so `synapse/otel.py` gives them its latency buckets, 5 ms to 10 s (`LATENCY_HISTOGRAMS`). A slower call reads as 10 s. A histogram that brings its own buckets keeps them: the HTTP durations and the Builder's tool rounds and counted tokens.

`promtool` is not required: `tests/test_grafana_provisioning.py` models the counting form and the certificate rules, and checks every series, label and label value in a dashboard or rule against the code. It runs `promtool check rules` too when the tool is installed.

**Check on the live stack (Task 13).** These cannot be seen from the files:
- Prometheus rules appear in Grafana's alert list, read-only.
- Exemplar dots show on the p95 panels and open Langfuse.
- The collector's own metrics carry the names the platform-health panel reads: `otelcol_receiver_refused_metric_points`, `otelcol_receiver_refused_log_records`, `otelcol_exporter_send_failed_metric_points`, `otelcol_exporter_send_failed_log_records`.
- The Builder histograms read as `synapse_assistant_tool_rounds_bucket` and `synapse_assistant_counted_tokens_bucket`, with no `{call}` or `{token}` unit suffix.
- The collector logs at `warn`, which hides the "Everything is ready" info line: do not wait for it. Its log shows none of `failed to resolve`, `401`, `x509`, `permission denied` or `error`.
- `otelcol-contrib validate --config=/etc/otelcol/config.yaml` passes with the plain env (empty `LANGFUSE_TLS_*`) and with the mTLS env. That proves `basicauth`, `bearertokenauth` with `filename`, `${file:}`, `${env:X:-}`, the OTTL `keep_keys`, `delete_key` and `IsMatch` statements and the filter's `"true"` span event condition parse on 0.159.0.
- After one Builder chat, on job `otel-collector-self`: `otelcol_exporter_sent_spans{exporter="otlp_http/langfuse"}` is above 0 and `otelcol_exporter_send_failed_spans` stays 0. Langfuse shows the turn with no 401, so `${file:}` trimmed the key file's newline.
- A span posted to 4318 is refused (no traces pipeline). One posted to 4319 with no token gets 401. One posted to 4319 with the token and a `service.name` other than `studio-assistant` is dropped by the filter, and nothing new appears in Langfuse.
- After `synapse rotate otel-traces-token --yes`, whose file has no trailing newline (as `stack.sh` writes it), and the printed recreate, the next chat's spans still arrive: `bearertokenauth` matches the token in the file.
- Leaf reload: force `scripts/pki.py renew` and wait 60 s. `otelcol_exporter_send_failed_spans` stays 0 and the next chat's spans arrive. If they do not, add `otel-collector` to the rotate recreate list instead of its exemption in `tests/test_setup_rotate.py`.
- `langfuse-tls` logs no refused `otel-collector` identity. The Go client offers ALPN `h2` and the proxy sets none, so expect HTTP/1.1.
- Prometheus lists `synapse_*` series with `job` set to the service name.
- Grafana reads `/run/secrets/grafana_admin_password` as uid 472 (the file is mode 600) and admin login works. It logs no `read-only file system`, `/api/search` returns the 7 dashboards, and its healthcheck's `wget` exists in the image.
- Before `stack.sh otel` under mTLS, `scripts/pki.py renew` issues `grafana-server` and `otel-collector-client`, and `synapse doctor pki.leaves` is ok.

## Masking rules

Each signal passes an allow-list in `synapse/otel.py`. A key that is not listed is dropped, not masked.

| Signal | Kept | Dropped |
|---|---|---|
| Metric | `METRIC_KEYS` and `DOMAIN_KEYS` labels; an exemplar keeps its trace and span ids only | Every other label, on every instrument (livekit's `room_id` and `job_id` too) |
| Log | Level, logger name, trace and span ids, `exception.type`. For `synapse.*` and `uvicorn.error` only: the format string (never its arguments), or the event name of a `json.dumps` event line, through `mask_text`, cut at a `?` and at 160 characters | Every other logger's body, formatted arguments, `extra` fields, code paths, exception message and stack trace |

`mask_text` withholds PINs, card numbers, keypad runs, secrets and customer ids. Names and free words stay out by structure: only format strings and event names leave, and Synapse code logs a string literal or a `json.dumps` line only (`tests/test_otel.py`).

## When something is wrong

- **No data.** Check `OTEL_EXPORTER_OTLP_ENDPOINT` in the service (`podman exec <c> env | grep OTEL`) and that `otel-collector` runs. It has no health check: read `podman logs synapse-otel-collector-1`.
- **No Builder traces in Langfuse.** Read the collector's log for the `otlp_http/langfuse` exporter. A 401 means the key pair is wrong, a TLS error means the `otel-collector-client` folder is missing or expired. A 401 in studio-assistant's log, from 4319, means the two holders read different tokens: recreate both with `STACK_OTEL=1`.
- **A new attribute is missing.** It is not on the allow-list. Add the key in `synapse/otel.py` only if it can never hold text or an id, with a test in `tests/test_otel.py`.
- **Stop it.** `podman stop synapse-grafana-1 synapse-prometheus-1 synapse-otel-collector-1`. Nothing else depends on them.
- **Turn it off.** `STACK_MTLS=1 scripts/stack.sh up` without `STACK_OTEL=1` recreates the services without the collector's address. Langfuse is unaffected.
