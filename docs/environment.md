# Environment variables not set in compose

These variables are read in code but are not set in `deploy/compose.yaml`. Each has a default, so a normal start needs none of them. Set one in the service's environment to change it.

| Name | Default | Meaning |
|---|---|---|
| `AUDIT_STRICT` | off | `1` raises on an unregistered audit reason. Unset logs an error and writes `unregistered`. Tests set it. |
| `CALL_COST_BUDGET_USD` | `0.05` | Spend limit for one process's usage ledger (the agent worker or the control service), not a whole call. Must be above 0. |
| `CALLER_ENDED_TOKEN_SECONDS` | `600` | How long a caller's keypad token still works after the call ends. |
| `CALLSTATE_PG_SCHEMA` | unset | Postgres schema for call-state, as a session `search_path`. For tests and staging copies. Lower-case SQL identifier. |
| `CALLSTATE_STRICT_TX` | off | `1` makes a write outside a transaction raise. Unset logs and counts it. Tests set it. |
| `CHAT_RETENTION_DAYS` | `30` | Days chat messages are kept. A value below 1 or not a number falls back to 30. |
| `CONNECTOR_MAX_CALLS` | `5` | Connector tool calls one call may make. A bad or sub-1 value gives 5. |
| `CONSOLE_BOOTSTRAP_FILE` | unset | Path of the console bootstrap file, passed to the console app at start. Unset passes none. |
| `CUSTOMER_CSP_MODE` | strict | `relaxed` drops the two trusted-types directives from the customer page CSP. Any other value stays strict. |
| `EGRESS_PORT` | `3128` | Listen port of the egress proxy and the demo connector. |
| `GUARD_TIMEOUT_S` | `3.0` | Seconds the guard check may take before it counts as timed out. |
| `KNOWLEDGE_APPROVED` | `<data>/approved` | Folder of approved knowledge entries. |
| `KNOWLEDGE_BACKEND` | unset | `module:attr` spec of a plug-in knowledge index. Unset builds the built-in index. |
| `KNOWLEDGE_DRAFTS` | `<data>/drafts` | Folder of knowledge drafts. |
| `KNOWLEDGE_GATE_THRESHOLD` | hard floor `0.6562` | Raises the answer gate above the floor. A value below the floor stops start-up. |
| `KNOWLEDGE_PLACEMENT` | `prefetch` | `prefetch` or `llm_node`: where the worker looks up knowledge. Anything else stops start-up. |
| `KNOWLEDGE_WITHDRAWN` | `<data>/withdrawn` | Folder of withdrawn knowledge entries. |
| `MEMORY_PORT` | `8801` | Listen port of the memory service. |
| `OBSERVER_QUEUE_MAX` | `100` | Length of each observer job queue. |
| `PROXY_UPSTREAM_GRACE` | `30.0` | Seconds the TLS proxy waits for its upstream. |
| `RETENTION_DAYS` | `90` | Days the memory service keeps facts. |
| `SYNAPSE_CLOSING_FEEDBACK` | on | `0` turns off the closing feedback question. Ending the call still works. |
| `TOOLS_AUDIT_FILE` | `/var/lib/synapse/tools-audit/tools-audit.jsonl` | Tool audit file the console and the call story read. |
| `VOICEPRINT_THRESHOLD` | `0.5` | Match score a voiceprint needs to count as the same voice. |
| `MANIFEST` | `deploy/manifest.toml` | Manifest `scripts/verify_manifest.py` checks. |
| `NARRATOR_VOICE` / `NARRATOR_SPEED` | `tara` / `1.05` | Voice and tempo factor for `scripts/tts_orpheus/gen.py`. |
| `ASR_MIN` / `ASR_REROLLS` | `0.85` / `2` | Minimum transcript match and re-rolls for the same narration script. |
