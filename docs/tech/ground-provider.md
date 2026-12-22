# Grounding providers

The knowledge service can ask an outside provider for evidence instead of its own index. The provider speaks `POST /v1/ground` (contract v0.1, a draft). This page says what Synapse sends, what it accepts and what happens when the provider fails. It is off by default.

## Turn it on

| Variable | Meaning |
|---|---|
| `KNOWLEDGE_GROUND_URL` | Provider base URL. Unset: the service works as before. |
| `KNOWLEDGE_GROUND_TOKEN_FILE` | File with the bearer token (mode 600). Required when the URL is set. |
| `KNOWLEDGE_GROUND_FALLBACK` | `builtin` (default while we migrate) or `none`. Use `none` for the held-out provider run, so a failure cannot hide behind the built-in index. |

An https URL gets mutual TLS like every other service call. Plain http is refused when `SYNAPSE_REQUIRE_TLS=1`.

## Run it on the mTLS stack

The knowledge service sits on the internal `offline` network and cannot reach the host. `STACK_GROUND=1` (needs `STACK_MTLS=1`) layers `deploy/compose.ground.yaml`. It adds `ground-relay`, a forward-only relay like `stt-relay`, and sets the three variables above on knowledge. TLS runs end to end through the relay.

1. Start the provider on the host, on port 8720 (`KNOWLEDGE_GROUND_PORT` changes it).
2. Run `STACK_MTLS=1 STACK_GROUND=1 scripts/stack.sh up`, or `recreate knowledge ground-relay` on a running stack. The flag is remembered like `STACK_QUIC`; `STACK_GROUND=0` drops it.
3. Give the provider the bearer in `.secrets/knowledge/ground_token`. The script makes it (mode 600, never printed) when the flag is on and the file is absent. To use the provider's own value, put it in that file first.

| Variable | Meaning |
|---|---|
| `KNOWLEDGE_GROUND_PORT` | Host port of the provider and the relay's one forward. Default 8720. |
| `KNOWLEDGE_GROUND_SERVER_NAME` | The name knowledge checks the provider's certificate for. The overlay sets `host.containers.internal`. Needs an https URL; blank is an error. |

The provider has its own identity, `ground-provider` (server only). It carries the names `host.containers.internal` and `127.0.0.1` and the URI `spiffe://synapse.internal/ground-provider`. It shares no key with Whisper or the speech server. The CA already permits both names, so no CA roll is needed.

Issue it once, then point the provider at `.pki/live/ground-provider-server` (`tls.crt`, `tls.key`, `ca.crt`):

```
.venv/bin/python scripts/pki.py renew
```

This command writes only the identities that are missing or due. Run it in the same shell setup as the renewer (`SYNAPSE_PKI_LEAF_HOURS` as in `.pki/leaf_hours`), or the new leaf gets the 24 h default.

The URL names `ground-relay`, which is not on the certificate, so knowledge checks the certificate for `KNOWLEDGE_GROUND_SERVER_NAME` (`host.containers.internal`). Knowledge also refuses any server whose URI is not `ground-provider`, before it sends the bearer. A blank `KNOWLEDGE_GROUND_SERVER_NAME` stops start-up.

Who may connect: the provider must require a client certificate, verify it against `ca.crt`, and accept only the `knowledge` identity (`spiffe://synapse.internal/knowledge`). Every container on the `offline` network can reach `ground-relay`, and every stack client holds a certificate from the same CA. The bearer is a second check, not the first.

**Renewal.** The certificate renewer (`scripts/pki.py watch`, the same process that renews every other identity) renews it inside the 8 h window and rewrites the files in place. It does not restart or signal the provider. Synapse's own servers reload every 30 s. The provider must reload the files or be restarted after each renewal, or knowledge fails the handshake and falls back (or answers 503 with `KNOWLEDGE_GROUND_FALLBACK=none`). The leaf lifetime on this machine is 336 h; the CA rolls about every 90 days (next about 2027-01-17), and a roll re-issues this leaf like the rest.

## Where it sits

The worker still calls `POST /search` with its 2.5 s timeout. The service checks the call state, then asks the provider layer (`synapse/knowledge/ground/`). The worker, `KnowledgeCheck` and the tier from call state do not change.

- Labels sent: `public`, plus `verified` for a verified call, plus `agent:<agent>` when call state names an agent. The label is access, so it never comes from a header. A document scoped to one agent must carry that label.
- Evidence becomes a `Passage`. Its id is prefixed with the provider's declared name. The service returns it in the usual `/search` shape.
- The deadline is 2.3 s less the time the call-state check took, less 0.5 s kept for the fallback (0.4 s plus the client's 0.1 s grace). The fallback has its own bound, so its answer is not thrown away late.

## What each outcome does

| Provider answer | Synapse does |
|---|---|
| found | Maps the evidence. The model writes the reply and `KnowledgeCheck` checks it. |
| none | Final: the refusal line. No retry, no fallback. Unknown or malformed reasons count as none. |
| none with reason `deadline` or `step_limit` | Unavailable. It says nothing about the documents. |
| 5xx, 429, timeout, transport error, bad body | Unavailable. The log code says which: `tls` (handshake, name or identity pin failed: fix the certificate), `closed` (the provider dropped the connection before answering; TLS 1.3 shows a client certificate it refused this way), `transport` (other), `json` or `schema` (the body). |
| Evidence with a label the caller may not read, a bad id, a sha256 that does not match the normalised text, no date, an old edition, a duplicate id, a text over 50,000 characters, or found with no evidence | Unavailable. |
| 401, 404, 422 and other 4xx | A config error: our request was refused. Logged at error level, code `config_http_<status>`. It falls through like an outage and is never cached. |

Unavailable goes to the built-in search when the fallback is on. The `/search` log line and span then carry `served=builtin` and `provider_error=<code>`, so a hidden outage still shows. Without the fallback the service answers 503, and the worker says its "search is down" line, which is not the refusal line.

## Failure handling

- **Capabilities.** The provider's capabilities must load before any evidence is accepted, and refresh every 5 s, in the background. A provider that is not `quotable`, not contract 0.x, or has no valid name is not used. Tags go only if it declares them.
- **Query limit.** A query over the provider's `limits.max_query_chars` is refused locally, never cut. The service's own 300 characters stay the ceiling.
- **Breaker.** Three failures in a row skip the provider for 10 s, then one probe goes through. A 429 with `Retry-After` skips it for that long (at most 30 s).
- **Start.** Nothing contacts the provider at start. A provider that is down leaves the service degraded, not stopped.
- **Deadline.** One wall-clock budget covers connect, send and the body. The body is capped at 1 MiB and must not be compressed.

## Cache

The layer keeps found and none answers for 60 s. The key is provider, index version, labels, edition date, the tags sent, top_k and the normalised question. Unavailable, config errors and fallback answers are never kept. The semantic answer cache (`cache.py`) is not used on this path.

The capabilities refresh also reads the provider's `index_version`, and a new version is a new key. A document the provider withdrew leaves within about 5 s if the version changes, and within 60 s if the provider does not change it. Nothing flushes the cache early.

## Not in the first cut

- No `as_of` on `/search`: a provider serves current editions only.
- The provider's draft answer is ignored.
- `gate_score` on this path is synthetic (1.0, or the gate when the provider says low confidence). Do not compare it with built-in scores. Nothing marks it in the console yet.
