# 9. Security and tracing (in progress)

This section covers the security controls and how to find a call's trace. Controls that were not checked in a browser or live are labelled.

## Langfuse traces

Open https://127.0.0.1:3000/ and sign in as `admin@synapse.local`. The password is in `.secrets/langfuse/admin_password`. `stack.sh up` also seeds a viewer login, `viewer@synapse.local`, whose password is `LANGFUSE_VIEWER_PASSWORD`.

- Every login sees every masked trace. There is no per-role limit.
- Read traces by API with `GET /api/public/v2/observations` and always give `fromStartTime` and `toStartTime`.
- The console call detail shows "Open trace" when `CONSOLE_TRACE_URL` is set.

### One call is several traces

Every observation of a call has the call id as its `sessionId`. Find a call by session id, not by one trace id.

- The main trace starts at `callstate POST /calls` and holds the agent session, LLM, TTS and tool spans, plus the call-state requests that carry the call's keypad or worker token.
- Requests that carry no such token start their own one-span trace, tied to the call by session id (console reads also by a link): observer signals, verdicts and coverage, the post-call review, the memory write, and console reads. This is deliberate, so a caller who knows a call id cannot add spans to its trace.
- The agent worker's job lifecycle (`job_entrypoint`, `room_disconnect`, `session_end_upload`) is its own trace.

A spoken call gives 5 to 20 traces, more when staff keep the call open in the console. The caller's transport (QUIC or WebRTC) does not change this.

Trace listing for new calls is unverified (row 27).

## Shared Langfuse tenancy

This Langfuse instance also serves another project, the sibling project tenant. Each tenant has its own organization, project and keys. Create your own and never use the admin login for app traffic.

- `stack.sh down` and `reset` keep the five Langfuse volumes.
- Only `reset --wipe-langfuse-instance` deletes them. It needs a terminal and the typed phrase shown on screen.
- Never reset the shared Langfuse instance: other tenants' traces live there.

## Mutual TLS and agent identities

Every service hop uses mutual TLS. Certificates belong to services only: the worker has one client certificate, `agent`, for every AI agent. Each worker request names the agent it acts as in `X-Synapse-Agent`.

| Variable | Values | Meaning |
|---|---|---|
| `SYNAPSE_AGENT_IDENTITY_CHECK` | `off`, `log`, `strict` (default) | Call-state compares the agent a worker request names with the call's active agent. `strict` refuses a mismatch or a missing name, `log` only records it |

One hop is plain http by design: Flow Studio's studio service inside the compose network (a recorded demo exception).

Log mode ran live with identities on and found no mismatches. The flip to `strict` is unverified (row 29).

## Audit and masking

- Call-state writes a hash-chained audit log. Verify it with `scripts/audit_verify.py verify --log-dir D --key-dir K`.
- Cue words (pin, cvv, security code and similar) withhold the numbers on that line in transcripts and traces.

| Console field | Role | Source | Not a chain check |
|---|---|---|---|
| `at`, `action`, `outcome` of a call's card acts (`GET /api/calls/{id}/actions`) | `calls.watch` (supervisor) | Call-state's plain `AUDIT_LOG`, cut down by an allowlist | The panel reads a file with no hash. It does not verify the HMAC chain |
