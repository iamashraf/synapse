# 9. Security and tracing (in progress)

This section covers the security controls and how to find a call's trace. Controls that were not checked in a browser or live are labelled.

## Langfuse traces

Open https://127.0.0.1:3000/ and sign in as `admin@synapse.local`. The password is in `.secrets/langfuse/admin_password` (decision 0110). `stack.sh up` also seeds a viewer login, `viewer@synapse.local`, whose password is `LANGFUSE_VIEWER_PASSWORD`.

- Every login sees every masked trace. There is no per-role limit.
- Read traces by API with `GET /api/public/v2/observations` and always give `fromStartTime` and `toStartTime`.
- The console call detail shows "Open trace" when `CONSOLE_TRACE_URL` is set.

Trace listing for new calls is unverified (row 27).

## Shared Langfuse tenancy

This Langfuse instance also serves another project, the sibling project tenant. Each tenant has its own organization, project and keys. Create your own and never use the admin login for app traffic.

- `stack.sh down` and `reset` keep the five Langfuse volumes.
- Only `reset --wipe-langfuse-instance` deletes them. It needs a terminal and the typed phrase shown on screen.
- Never reset the shared Langfuse instance: other tenants' traces live there.

## Mutual TLS and agent identities

Every service hop uses mutual TLS. Each AI agent can present its own client certificate.

| Variable | Values | Meaning |
|---|---|---|
| `SYNAPSE_AGENT_IDENTITIES` | `off` (default), `on` | `on`: each call presents the active agent's certificate. A missing one fails |
| `SYNAPSE_AGENT_IDENTITY_CHECK` | `off`, `log` (default), `strict` | Call-state compares the agent in the client certificate with the call's active agent. `log` records a mismatch, `strict` refuses it |
| `SYNAPSE_AGENT_IDENTITY_LEGACY` | `0`, `1` | `1` allows the bare `agent` identity in `strict` |

One hop is plain http by design: Flow Studio's studio service inside the compose network (a recorded demo exception).

Log mode ran live with identities on and found no mismatches. The flip to `strict` is unverified (row 29).

## Audit and masking

- Call-state writes a hash-chained audit log. Verify it with `scripts/audit_verify.py verify --log-dir D --key-dir K`.
- Cue words (pin, cvv, security code and similar) withhold the numbers on that line in transcripts and traces.

| Console field | Role | Source | Not a chain check |
|---|---|---|---|
| `at`, `action`, `outcome` of a call's card acts (`GET /api/calls/{id}/actions`) | `calls.watch` (supervisor) | Call-state's plain `AUDIT_LOG`, cut down by an allowlist | The panel reads a file with no hash. It does not verify the HMAC chain |

Verified: row 28. Row 30 (the mTLS proof script) is unverified.
