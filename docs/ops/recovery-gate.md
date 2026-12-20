# Recovery gate

The recovery gate is a small host service that lets the A2A recovery agent restart one broken stack service. It exists because the agent runs in a container and must not hold podman or compose access. The gate holds that power and applies strict guards.

It serves HTTPS with mutual TLS on `127.0.0.1:8731`. Only the `recovery-agent` client identity gets answers.

## Start it for the demo

The gate refuses to start unless `STACK_MTLS=1`, so a recreate never drops the mTLS posture. It reads the stack flags once at start and reuses them for every recreate.

```
STACK_MTLS=1 .venv/bin/python scripts/recovery_gate.py serve
```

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
| `GET /v1/health` | 200 | Service states, swap, hold flags |
| `POST /v1/recover` | 200 | Recreated and healthy (`dry_run` result in dry-run mode) |
| `POST /v1/recover` | 400 | Bad body |
| any | 403 | Wrong client identity, or service not allow-listed |
| `POST /v1/recover` | 409 | Service not unhealthy long enough, or another recovery is running |
| `POST /v1/recover` | 429 | Escalate to a person; `reason` says why |
| `POST /v1/recover` | 502 | Recreate failed; the service is now held |
| unknown path or wrong method | 404 or 405 | |

The recover body needs `service` and `reason_code`. An optional `traceparent` ties the audit row to a trace.

## Guards

| Guard | Rule |
|---|---|
| Allow-list | Only `knowledge`. Never a `demo-*` service, Langfuse or the gate itself |
| Identity | Client certificate must be `recovery-agent` |
| Broken time | At least 60 s broken before a recreate |
| Cooldown | 10 min between attempts per service |
| Caps | 2 per service and 3 in total per hour |
| Swap | Host swap above 6 GB escalates |
| One at a time | A lock allows a single recovery |
| Posture | Env variable names must match after the recreate, else the service is held |
| Failure | A failed recovery holds the service |
| STOP file | Any call escalates while the file exists |

Every decision writes a row to the audit chain.

## Clear a held service

A held service is never recreated until a person clears it. Fix the cause first, then run:

```
.venv/bin/python scripts/recovery_gate.py clear knowledge
```

## Dry run

`serve --dry-run` runs the precheck only and never recreates. Use it to check the wiring and the certificates.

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
