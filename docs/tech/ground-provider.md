# Grounding providers

The knowledge service asks outside providers for evidence. A provider speaks `POST /v1/ground` (contract v0.1, a draft). This page says what Synapse sends, what it accepts and what happens when a provider fails.

## The grounding file

`deploy/grounding.toml` lists the providers and the routes that pick them. `KNOWLEDGE_GROUNDING_FILE` points elsewhere. Compose mounts the file read-only into knowledge, so adding a provider is an edit and a restart, not an image rebuild.

```toml
default_max_query_chars = 300      # optional; used only when a provider's capabilities declare no limit

[providers.citetrail]
url = "https://ground-relay:8720"
secret_file = "/run/secrets/knowledge_ground_token"   # mode-600 file; a literal token or api_key field is refused
server_name = "host.containers.internal"              # optional; needs https
peer = "ground-provider"                              # optional; the stack identity the provider must hold
timeout_s = 5.0                                       # optional cap per search

[[route]]
scope = ["support"]       # optional: the call's agent
tags = ["cards"]          # optional: any of the question's tags
primary = "citetrail"
fallback = ["citesearch"] # optional, at most 3, in order

[[route]]                 # the default: no scope, no tags, last
primary = "citetrail"
```

- The first route that matches, in file order, serves the question. A scope that no route names goes to the default route. A route with both `scope` and `tags` needs both to match.
- Inside a route, only Unavailable moves to the next fallback. A none from a provider is final: no other provider is asked, in this route or any other. Answers are never merged.
- A provider has one client, one breaker and one capabilities state, shared by every route that names it.
- The deadline of one provider is the smaller of its `timeout_s` and what is left of `KNOWLEDGE_TIMEOUT_S` (less 0.2 s for the reply and the client's 0.1 s grace).
- An https URL gets mutual TLS like every other service call. Plain http is refused when `SYNAPSE_REQUIRE_TLS=1`.

**Start.** No file, no providers, no default route, an https entry on a stack with no client certificates, or a plain http URL under `SYNAPSE_REQUIRE_TLS=1` stops the service. The message is one line naming the file and the entry, never a value. A provider that is merely down at start leaves the service degraded, not stopped.

## Run it on the mTLS stack

The knowledge service sits on the internal `offline` network and cannot reach the host. `STACK_GROUND=1` (needs `STACK_MTLS=1`) layers `deploy/compose.ground.yaml`. It adds `ground-relay`, a forward-only relay like `stt-relay`, and only adds the token secret to knowledge. The url, name and token path are the `citetrail` entry of the grounding file. TLS runs end to end through the relay.

1. Start the provider on the host, on port 8720 (`KNOWLEDGE_GROUND_PORT` changes it).
2. Run `STACK_MTLS=1 STACK_GROUND=1 scripts/stack.sh up`, or `recreate knowledge ground-relay` on a running stack. The flag is remembered like `STACK_QUIC`; `STACK_GROUND=0` drops it.
3. Give the provider the bearer in `.secrets/knowledge/ground_token`. The script makes it (mode 600, never printed) when the flag is on and the file is absent. To use the provider's own value, put it in that file first.

| Variable | Meaning |
|---|---|
| `KNOWLEDGE_GROUND_PORT` | Host port of the provider and the relay's one forward. Default 8720. The url in the grounding file must use the same port. |

The provider has its own identity, `ground-provider` (server only). It carries the names `host.containers.internal` and `127.0.0.1` and the URI `spiffe://synapse.internal/ground-provider`. It shares no key with Whisper or the speech server. The CA already permits both names, so no CA roll is needed.

Issue it once, then point the provider at `.pki/live/ground-provider-server` (`tls.crt`, `tls.key`, `ca.crt`):

```
.venv/bin/python scripts/pki.py renew
```

This command writes only the identities that are missing or due. Run it in the same shell setup as the renewer (`SYNAPSE_PKI_LEAF_HOURS` as in `.pki/leaf_hours`), or the new leaf gets the 24 h default.

The URL names `ground-relay`, which is not on the certificate, so knowledge checks the certificate for the entry's `server_name` (`host.containers.internal`). Knowledge also refuses any server whose URI is not the entry's `peer`, before it sends the bearer. A blank `server_name` stops start-up.

Who may connect: the provider must require a client certificate, verify it against `ca.crt`, and accept only the `knowledge` identity (`spiffe://synapse.internal/knowledge`). Every container on the `offline` network can reach `ground-relay`, and every stack client holds a certificate from the same CA. The bearer is a second check, not the first.

**Renewal.** The certificate renewer (`scripts/pki.py watch`, the same process that renews every other identity) renews it inside the 8 h window and rewrites the files in place. It does not restart or signal the provider. Synapse's own servers reload every 30 s. The provider must reload the files or be restarted after each renewal, or knowledge fails the handshake and tries the route's next provider, or answers 503. The leaf lifetime on this machine is 336 h; the CA rolls about every 90 days (next about 2027-01-17), and a roll re-issues this leaf like the rest.

## Where it sits

The worker still calls `POST /search` with its `KNOWLEDGE_TIMEOUT_S` timeout. The service checks the call state, then asks the provider layer (`synapse/knowledge/ground/`). The worker, `KnowledgeCheck` and the tier from call state do not change.

- Labels sent: `public`, plus `verified` for a verified call, plus `agent:<agent>` when call state names an agent. The label is access, so it never comes from a header. A document scoped to one agent must carry that label.
- Evidence becomes a `Passage`. Its id is prefixed with the provider's declared name. The service returns it in the usual `/search` shape.
- The budget is `KNOWLEDGE_TIMEOUT_S` less 0.2 s, less the time the call-state check took. Each provider of the route takes what is left of it, up to its own `timeout_s`.

## What each outcome does

| Provider answer | Synapse does |
|---|---|
| found | Maps the evidence. The model writes the reply and `KnowledgeCheck` checks it. |
| none | Final: the refusal line. No retry, no fallback, no other route. Unknown or malformed reasons count as none. |
| none with reason `deadline` or `step_limit` | Unavailable. It says nothing about the documents. |
| 5xx, 429, timeout, transport error, bad body | Unavailable. The log code says which: `tls` (handshake, name or identity pin failed: fix the certificate), `closed` (the provider dropped the connection before answering; TLS 1.3 shows a client certificate it refused this way), `transport` (other), `json` or `schema` (the body). |
| Evidence with a label the caller may not read, a bad id, a sha256 that does not match the normalised text, no date, an old edition, a duplicate id, a text over 50,000 characters, or found with no evidence | Unavailable. |
| 401, 404, 422 and other 4xx | A config error: our request was refused. Logged at error level, code `config_http_<status>`. It moves to the next fallback like an outage and is never cached. |

Unavailable moves to the route's next fallback. The `/search` log line and span carry `served=<provider name or cache>` and `provider_error=<code of the first failure>`, so a hidden outage still shows. When the last provider of the route is unavailable, the service answers 503, and the worker says its "search is down" line, which is not the refusal line.

## Failure handling

- **Capabilities.** The provider's capabilities must load before any evidence is accepted, and refresh every 5 s, in the background. A provider that is not `quotable`, not contract 0.x, or has no valid name is not used. Tags go only if it declares them.
- **Query limit.** A query over the provider's `limits.max_query_chars` is refused locally, never cut. A provider that declares none gets `default_max_query_chars`. `/search` itself refuses a question over 2000 characters.
- **Breaker.** Three failures in a row skip the provider for 10 s, then one probe goes through. A 429 with `Retry-After` skips it for that long (at most 30 s).
- **Start.** Nothing contacts the provider at start. A provider that is down leaves the service degraded, not stopped.
- **Deadline.** One wall-clock budget covers connect, send and the body. The body is capped at 1 MiB and must not be compressed.

## Cache

The layer keeps found and none answers for 60 s. The key is the serving provider's name, its index version, labels, edition date, the tags sent, top_k and the normalised question. Unavailable and config errors are never kept. Each provider of the route is looked up in turn, so a fallback's cached answer can serve while the primary is down.

The capabilities refresh also reads the provider's `index_version`, and a new version is a new key. A document the provider withdrew leaves within about 5 s if the version changes, and within 60 s if the provider does not change it. Nothing flushes the cache early.

## Documents

The console Documents pages keep the approved source. Approve moves a draft into the approved folder (`KNOWLEDGE_APPROVED`). Withdraw moves it to the withdrawn folder. An edition does both in one step.

Synapse does not search these files. The provider ingests an export of the approved folder and the bank's own documents, so a change reaches callers after the provider's next ingest and a new `index_version`.

## Not in the first cut

- No `as_of` on `/search`: a provider serves current editions only.
- The provider's draft answer is ignored.
- `gate_score` on this path is synthetic (1.0, or the gate when the provider says low confidence). Do not compare it with built-in scores. Nothing marks it in the console yet.
