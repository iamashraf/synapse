# Environment variables not set in compose

These variables are read in code but are not set in `deploy/compose.yaml`. The exceptions are `STORE_BACKEND` and `FLOW_EXEC`: compose sets them from your shell or `.env`. Each has a default, so a normal start needs none of them. Set one in the service's environment to change it.

| Name | Default | Meaning |
|---|---|---|
| `AUDIT_STRICT` | off | `1` raises on an unregistered audit reason. Unset logs an error and writes `unregistered`. Tests set it. |
| `CALL_COST_BUDGET_USD` | `0.05` | Spend limit for one process's usage ledger (the agent worker or the control service), not a whole call. Must be above 0. |
| `CALLER_ENDED_TOKEN_SECONDS` | `600` | How long a caller's keypad token still works after the call ends. |
| `CALLSTATE_PG_SCHEMA` | unset | Postgres schema for call-state, as a session `search_path`. For tests and staging copies. Lower-case SQL identifier. |
| `CALLSTATE_STRICT_TX` | off | `1` makes a write outside a transaction raise. Unset logs and counts it. Tests set it. |
| `CHAT_RETENTION_DAYS` | `30` | Days chat messages are kept. A value below 1 or not a number falls back to 30. |
| `CONNECTOR_MAX_CALLS` | `5` | Connector tool calls one call may make. A bad or sub-1 value stops call-state at start. The agent worker uses 5 instead. |
| `CONSOLE_BOOTSTRAP_FILE` | unset | Path of the console bootstrap file, passed to the console app at start. Unset passes none. |
| `CUSTOMER_CSP_MODE` | strict | `relaxed` drops the two trusted-types directives from the customer page CSP. Any other value stays strict. |
| `EGRESS_PORT` | `3128` | Listen port of the egress proxy and the demo connector. |
| `FLOW_EXEC` | `graph` with Postgres, else empty | Which engine runs a flow in call-state. `graph`: one compiled LangGraph graph per flow version, checkpointed in call-state's Postgres. Empty or `machine`: the state machine, with a LangGraph mirror in the worker. `graph` needs `STORE_BACKEND=postgres`, or call-state stops at start. The machine refuses a typed schema-2 flow (state, set, when or a call step) at publish and at call start. `scripts/stack.sh` reads it from `.env`; with `STORE_BACKEND=sqlite` and no `FLOW_EXEC` line it runs the machine. |
| `GUARD_TIMEOUT_S` | `3.0` | Seconds the guard check may take before it counts as timed out. |
| `KNOWLEDGE_APPROVED` | `<data>/approved` | Folder of approved uploads. Synapse does not search it. The sync engine sends it to providers that take documents (see [ground-provider](tech/ground-provider.md#document-sync)). |
| `KNOWLEDGE_DRAFTS` | `<data>/drafts` | Folder of knowledge drafts. |
| `KNOWLEDGE_GATE_THRESHOLD` | hard floor `0.6562` | Moves only the `low_confidence` marker (a found answer scoring under this value plus 0.05 offers the caller a human). It does not refuse anything: the provider decides found or none. A value below the floor stops start-up. |
| `KNOWLEDGE_GROUNDING_FILE` | `deploy/grounding.toml` | The grounding file: providers and the routes that pick them. A missing or bad file stops start-up. See [ground-provider](tech/ground-provider.md). |
| `KNOWLEDGE_PLACEMENT` | `prefetch` | `prefetch` or `llm_node`: where the worker looks up knowledge. Anything else stops start-up. |
| `KNOWLEDGE_SYNC_EVENT_RETENTION_DAYS` | `30` | Days the knowledge service keeps a document-sync event after the console has acknowledged it. A whole number from 1 to 3650, or start-up stops. Events the console has not acknowledged are never deleted. See [ground-provider](tech/ground-provider.md#document-sync). |
| `KNOWLEDGE_TIMEOUT_S` | `6.5` (code and `deploy/compose.yaml`) | The overall budget of one knowledge search, call-state check included. Set it on `knowledge` and `agent` (compose does). At least 0.5, or start-up stops. The worker's prefetch budget is this plus 0.5 s and the router keeps 0.2 s of it for the reply. A provider's `timeout_s` is honoured up to this budget less 0.3 s; a larger one is clamped at start with a logged warning. The compose default lets citetrail's `timeout_s = 5.0` run in full. While a search runs the caller hears the rotating filler at `SPEECH_FILLER_DELAY` by default (with `SPEECH_KNOWLEDGE_ACK=1`, one short ack ("Let me check.") at `SPEECH_ACK_DELAY`, 0.8 s, instead), then silence until the answer or the budget ends. |
| `KNOWLEDGE_WITHDRAWN` | `<data>/withdrawn` | Folder of withdrawn knowledge entries. |
| `MEMORY_PORT` | `8801` | Listen port of the memory service. |
| `OBSERVER_QUEUE_MAX` | `100` | Length of each observer job queue. |
| `PROXY_UPSTREAM_GRACE` | `30.0` | Seconds the TLS proxy waits for its upstream. |
| `RETENTION_DAYS` | `90` | Days the memory service keeps facts. |
| `STORE_BACKEND` | `postgres` | Call-state's store: `postgres` or `sqlite` (one file). `postgres` needs the layer `deploy/compose.callstate-pg.yaml` and the `callstate-postgres` service, which `scripts/stack.sh up` adds unless `.env` says `sqlite`. A default stack runs Postgres with the graph engine. |
| `SYNAPSE_CLOSING_FEEDBACK` | on | `0` turns off the closing feedback question. Ending the call still works. |
| `SYNAPSE_TRACE_MASK_IDENTITY` | `1` (code and `deploy/compose.yaml`) | Masks caller names and contact details in every span and log line sent to Langfuse or the collector. Only `0` turns it off, for debugging: each service then logs a WARNING at start and once per call. See [tracing](tech/tracing.md#caller-identity). |
| `TOOLS_AUDIT_FILE` | `/var/lib/synapse/tools-audit/tools-audit.jsonl` | Tool audit file the console and the call story read. |
| `VOICEPRINT_THRESHOLD` | `0.5` | Match score a voiceprint needs to count as the same voice. |
| `MANIFEST` | `deploy/manifest.toml` | Manifest `scripts/verify_manifest.py` checks. |

## Set in compose, off by default

Compose passes these with a default of `0`; set `1` in your shell or `.env` to turn one on.

| Name | Default | Meaning |
|---|---|---|
| `HANDOFF_PRESEARCH` | `0` (off) | `1`: a transfer to a knowledge agent starts that agent's search for the caller's question at the transfer call, so the ground time overlaps the hand-off. The query is masked and scoped as the agent's own search is, and is used only when the agent asks the same words; otherwise it is cancelled. See [latency-budget](ops/latency-budget.md). |
| `WARM_AT_HANDOFF` | `0` (off) | `1`: a hand-off to a knowledge agent sends one 1-token request with that agent's fixed prompt prefix, so its cache is written while the search runs. It costs about 2k cache-write tokens per hand-off. The request is capped at 5 s (`WARM_TIMEOUT_S` in `synapse/workers/prefix_warm.py`, a constant, not an environment variable) and no reply waits for it. A chat call is never warmed. See [latency-budget](ops/latency-budget.md). |
