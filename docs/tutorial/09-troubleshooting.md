# 11. Troubleshooting

This table lists common failures on the demo stack, each with its cause and fix.

| Symptom | Cause | Fix |
|---|---|---|
| Browser warns about `https://127.0.0.1:3000` | The local CA is not trusted | [Trust the CA](03-trust-the-ca-and-urls.md) |
| `curl` fails with a certificate error | `curl` does not use your keychain CA | Add `--cacert <repo>/.pki/ca/ca.crt` |
| Call-state `/healthz` returns `403` | Anonymous callers are refused by policy | None. `403` means up and refusing |
| Langfuse login loops | The page was opened as `localhost` | Use `https://127.0.0.1:3000/` |
| Console shows a host error | Console accepts one exact host | Open `http://localhost:8900/` |
| Chat replies with a `400` about "workspace usage limits" | The Anthropic Console workspace hit its spend limit | Raise the limit in the Anthropic Console. No code change |
| Calls wait for an agent for about 10 seconds | The `agent` replicas were just recreated | Wait for `stack.sh status` to show both healthy |
| Calls refused after a few days | Client certificates expired | Run `STACK_DEMO=1 STACK_MTLS=1 scripts/synapse rotate leaf --yes` ([section 10](10-operations.md)) |
| `seed` says STACK_DEMO is not set | The demo layer is off | Prefix the command with `STACK_DEMO=1` |
| `up` says a port is in use | Another process holds it | Free the port. Do not `down` a shared machine |
| Verification locked out a customer | Three wrong PINs, or five wrong dates of birth in 24 hours | A PIN lock ends 24 hours after the last miss. A supervisor can lift either lock on the Customer locks page. Or use another demo customer |
| A wrong PIN on the customer page | The page shows "That PIN did not match" and keeps the pad open | Type the PIN again. The same words show for a wrong PIN, an unknown ID and a locked account. After 3 misses on a call the page asks for a person |
| A chat ended on its own | No message for 10 minutes, or the chat reached 30 minutes | Start a new chat. The page says the session expired |
| A person's reply shows as "A person" | The customer page labels a typed reply from the desk this way | None. It is the expected label |

## Where to look

- Logs, read only: `scripts/stack.sh logs [service]` or `podman logs synapse-agent-1`.
- Call audit rows: console Audit log, or the call-state audit directory.
- A call's trace: [section 9](09-security-and-tracing.md).
