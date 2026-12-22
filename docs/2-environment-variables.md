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
| `KNOWLEDGE_APPROVED` | `<data>/approved` | Folder of approved knowledge entries. |
| `KNOWLEDGE_BACKEND` | unset | `module:attr` spec of a plug-in knowledge index. Unset builds the built-in index. |
| `KNOWLEDGE_DRAFTS` | `<data>/drafts` | Folder of knowledge drafts. |
| `KNOWLEDGE_GATE_THRESHOLD` | hard floor `0.6562` | Raises the answer gate above the floor. A value below the floor stops start-up. |
| `KNOWLEDGE_GROUND_FALLBACK` | `builtin` | `builtin` or `none`: what answers when the grounding provider is unavailable. Only read when `KNOWLEDGE_GROUND_URL` is set. |
| `KNOWLEDGE_GROUND_PORT` | `8720` | Read by `deploy/compose.ground.yaml` (`STACK_GROUND=1`): the host port of the grounding provider and of the relay's forward. |
| `KNOWLEDGE_GROUND_SERVER_NAME` | unset | The name the provider's certificate is checked for, when the URL names a relay in front of it. Needs an https URL. `STACK_GROUND=1` sets `host.containers.internal`. Blank is an error. |
| `KNOWLEDGE_GROUND_TOKEN_FILE` | unset | Mode 600 file with the grounding provider's bearer token. Required when `KNOWLEDGE_GROUND_URL` is set. |
| `KNOWLEDGE_GROUND_URL` | unset | Base URL of a grounding provider (`POST /v1/ground`). Unset: the built-in index answers. See [ground-provider](tech/ground-provider.md). |
| `KNOWLEDGE_PLACEMENT` | `prefetch` | `prefetch` or `llm_node`: where the worker looks up knowledge. Anything else stops start-up. |
| `KNOWLEDGE_TIMEOUT_S` | `2.5` | Seconds one knowledge search may take. Set it on `knowledge` and `agent` (compose does). Above 0, or start-up stops. The worker's prefetch budget is this plus 0.5 s and the router keeps 0.2 s of it for the reply. A provider's own timeout only helps below it. |
| `KNOWLEDGE_WITHDRAWN` | `<data>/withdrawn` | Folder of withdrawn knowledge entries. |
| `MEMORY_PORT` | `8801` | Listen port of the memory service. |
| `OBSERVER_QUEUE_MAX` | `100` | Length of each observer job queue. |
| `PROXY_UPSTREAM_GRACE` | `30.0` | Seconds the TLS proxy waits for its upstream. |
| `RETENTION_DAYS` | `90` | Days the memory service keeps facts. |
| `STORE_BACKEND` | `postgres` | Call-state's store: `postgres` or `sqlite` (one file). `postgres` needs the layer `deploy/compose.callstate-pg.yaml` and the `callstate-postgres` service, which `scripts/stack.sh up` adds unless `.env` says `sqlite`. A default stack runs Postgres with the graph engine. |
| `SYNAPSE_CLOSING_FEEDBACK` | on | `0` turns off the closing feedback question. Ending the call still works. |
| `TOOLS_AUDIT_FILE` | `/var/lib/synapse/tools-audit/tools-audit.jsonl` | Tool audit file the console and the call story read. |
| `VOICEPRINT_THRESHOLD` | `0.5` | Match score a voiceprint needs to count as the same voice. |
| `MANIFEST` | `deploy/manifest.toml` | Manifest `scripts/verify_manifest.py` checks. |
