# Recovery gate

The recovery gate is a small host service that lets the A2A recovery agent restart one broken stack service. It exists because the agent runs in a container and must not hold podman or compose access. The gate holds that power and applies strict guards.

It serves HTTPS with mutual TLS on `127.0.0.1:8731`. Only the `recovery-agent` client identity gets answers.

## Start it for the demo

The gate refuses to start unless `STACK_MTLS=1`, so a recreate never drops the mTLS posture. It reads the stack variables once at start and reuses them for every recreate. That includes paths such as `KNOWLEDGE_CORPUS_DIR` and `SYNAPSE_PKI_DIR`, and `COMPOSE_PROJECT`. Start it from the same shell settings as the stack. The gate works on a private copy of `results/stack/choice.*`, so it never rewrites your remembered choices.

The gate passes `TMPDIR` to the stack child, along with `PATH`, `HOME` and the pinned variables. On macOS podman keeps its machine API socket under `TMPDIR`, so without it `podman compose` cannot reach docker-compose and every recreate fails. Dry-run cannot prove this, because the precheck never calls compose. So `serve` runs `podman compose ls` in the same environment before it listens, and exits 2 if that fails. A failed precheck or recreate also logs one line to `synapse.recovery`: the exit code and the last stderr line, with any `KEY=value` shown as `KEY=<hidden>`.

```
STACK_MTLS=1 .venv/bin/python scripts/recovery_gate.py serve
```

- It binds `127.0.0.1` only and refuses any other host.
- Certificates come from the `recovery-server` folder under `.pki/live/`.
- State and the STOP file live in `results/stack/recovery/`.
- The audit chain lives in the same folder.

## Connect the A2A agent

The agent reads four environment variables.

| Variable | Meaning |
|---|---|
| `A2A_GATE_URL` | Base URL, for example `https://127.0.0.1:8731` |
| `A2A_GATE_CERT` | Client certificate of `recovery-agent` |
| `A2A_GATE_KEY` | Its private key |
| `A2A_GATE_CA` | CA that signed the gate certificate |

## Endpoints

| Call | Status | Meaning |
|---|---|---|
| `GET /v1/health` | 200 | Service states, swap, hold flags. `state` is running, exited, paused, absent, starting or unknown. `unknown` means podman failed, hung or answered something unreadable. It is never broken, so a recover call gets 409 `not_unhealthy`. `swap_gb` is null when sysctl fails |
| `POST /v1/recover` | 200 | Recreated and healthy (`dry_run` result in dry-run mode) |
| `POST /v1/recover` | 400 | Bad body |
| any | 403 | Wrong client identity, or service not allow-listed |
| `POST /v1/recover` | 409 | Service not unhealthy long enough, or another recovery is running |
| `POST /v1/recover` | 429 | Escalate to a person; `reason` says why |
| `POST /v1/recover` | 502 | Recreate failed. `held` is true and the service is held, except when the precheck refused: then `held` is false |
| any | 503 | `audit_unavailable`: the audit chain could not be written. `state_unavailable`: the state file could not be written, or its lock stayed busy for 2 s. No recreate happens in either case |
| unknown path or wrong method | 404 or 405 | |

The recover body needs `service` and `reason_code`. An optional W3C `traceparent` puts its 32-hex trace id in the `call_id` field of every audit row for that call (deny, allow, outcome). The row has no `call_id` (null) when the client sends none or an invalid or all-zero one. The response `trace_id` is then a fresh id that is not stored. The gate checks the client identity before it reads the body, and writes at most one audit row a minute per wrong identity.

## Client note

Other services on this host (callstate, stt, livekit, langfuse, grafana) also present server certificates for `127.0.0.1`. A hostname check does not prove the peer is the gate. The client must pin the URI SAN `spiffe://synapse.internal/recovery`.

## Guards

| Guard | Rule |
|---|---|
| Allow-list | Only `knowledge`. Never a `demo-*` service, Langfuse or the gate itself |
| Identity | Client certificate must be `recovery-agent` |
| Broken time | At least 60 s broken before a recreate |
| Cooldown | 10 min between attempts per service |
| Caps | 2 per service and 3 in total per hour |
| Swap | Host swap above the limit escalates. The limit is 6 GB. `serve --max-swap-gb N` changes it, from 1 to 10, else `serve` exits 2. The default stays 6. Set it only for a deliberate run the owner approved. It is a flag, never an environment variable |
| One at a time | A lock allows a single recovery |
| Posture | Env names, mount paths, network mode and image id (no values) must match after the recreate, else the service is held. An absent container is compared with its last healthy posture; with none the gate holds it as `no_baseline` |
| Crash | The gate marks a recreate as pending before it starts. A pending marker left by another or a dead gate holds the service as `interrupted`; the marker of the running gate does not show as a hold while its recovery runs. The recreate child keeps the lock while it runs |
| Root | `serve` refuses to start unless the stack root (where the script sits) owns the live stack |
| Failure | A failed recovery holds the service |
| STOP file | Any call escalates while the file exists |

Every decision writes a row to the audit chain.

## Clear a held service

A held service is never recreated until a person clears it. Fix the cause first, then run:

```
.venv/bin/python scripts/recovery_gate.py clear knowledge
```

`clear` also restarts the 60 s broken-for count. A recover call that gets 409 `busy` with no recovery running means a stack.sh child still holds the lock: find it with `lsof results/stack/recovery/lock` and stop it. Each busy call still counts against the caps.

## Known limits

- The gate does not escalate a podman outage. State `unknown` gives 409 `not_unhealthy` for as long as podman fails; the agent reads `state` and escalates itself.
- A dry run never counts against the caps, so prechecks can run back to back.
- The stack root is checked once, at `serve` start.

## Dry run

`serve --dry-run` runs the precheck only and never recreates. Use it to check the wiring and the certificates. A dry run writes a `dry run` audit row and does not count against the caps.

## Inject a failure

```
.venv/bin/python scripts/recovery_gate.py inject knowledge
```

This stops `synapse-knowledge-1`. It refuses every other name with exit code 2.

## STOP file

Create `results/stack/recovery/STOP` to stop all recovery at once. Delete it to resume. No restart is needed.

## Left out

- Services other than `knowledge`.
- Restarting the gate, Langfuse or any `demo-*` container.
- Any shell, image build or volume action.
- A second approver. The agent decides within the guards.
