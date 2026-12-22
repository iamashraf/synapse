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
- `KNOWLEDGE_TIMEOUT_S` is the overall budget of one search. The deadline of one provider is the smaller of its `timeout_s` and what is left of that budget (less 0.2 s for the reply, the call-state check's time and the client's 0.1 s grace). A `timeout_s` above `KNOWLEDGE_TIMEOUT_S` less 0.3 s is clamped at start, with a warning in the log. The default, in code and in compose, is 6.5, so the shipped `timeout_s = 5.0` for citetrail is reachable on the stack and on the host. The floor of `KNOWLEDGE_TIMEOUT_S` is 0.5.
- The caller hears silence while a search runs: one filler line at 0.6 s (`SPEECH_FILLER_DELAY`), then nothing until the answer arrives or the budget ends, up to about 6.5 s on the stack. Then the search-down line plays, followed by the offer to pass the question to a person when the call can escalate (a yes escalates). Keep the provider's real latency well under the budget. Each turn records its longest silence after a filler as `synapse.turn.latency.filler_silence` and the `filler_silence` stage of `synapse.turn.stage`.
- An https URL gets mutual TLS like every other service call. Plain http is refused when `SYNAPSE_REQUIRE_TLS=1` or `TLS_CLIENT_DIR` is set, so the bearer and the question never cross a TLS stack in cleartext. Plain http is for a stack with neither (tests and a local run).

**Start.** No file, no providers, no default route, an unknown `peer` (it must be a stack identity with a server certificate in `synapse/pki/spec.py`), an https entry on a stack with no client certificates, or a plain http URL under `SYNAPSE_REQUIRE_TLS=1` or with `TLS_CLIENT_DIR` set stops the service. The message is one line naming the file and the entry, never a value. A provider that is merely down at start leaves the service degraded, not stopped.

## Run it on the stack

Knowledge sits on the internal `offline` network and cannot reach the host. `deploy/compose.mtls.yaml` adds `ground-relay`, a forward-only relay like `stt-relay`, with one `EGRESS_FORWARD` entry per provider port. Knowledge waits for the relay to be healthy. TLS runs end to end through the relay. The url, name and token path are the `citetrail` entry of the grounding file.

Grounding is not optional. A plain-http stack (no `STACK_MTLS=1`) has no client certificates, so knowledge would stop at start. `scripts/stack.sh up` refuses first: it says `STACK_MTLS=1` is needed and starts nothing. It also refuses when `deploy/grounding.toml` does not load.

1. Start the provider on the host, on port 8720.
2. Run `STACK_MTLS=1 scripts/stack.sh up`, or `recreate knowledge ground-relay` on a running stack.
3. Give the provider the bearer in `.secrets/knowledge/ground_token`. The script makes it (mode 600, never printed) when the file is absent. To use the provider's own value, put it in that file first.

The provider has its own identity, `ground-provider` (server only). It carries the names `host.containers.internal` and `127.0.0.1` and the URI `spiffe://synapse.internal/ground-provider`. It shares no key with Whisper or the speech server. The CA already permits both names, so no CA roll is needed.

Issue it once, then point the provider at `.pki/live/ground-provider-server` (`tls.crt`, `tls.key`, `ca.crt`):

```
.venv/bin/python scripts/pki.py renew
```

This command writes only the identities that are missing or due. Run it in the same shell setup as the renewer (`SYNAPSE_PKI_LEAF_HOURS` as in `.pki/leaf_hours`), or the new leaf gets the 24 h default.

The URL names `ground-relay`, which is not on the certificate, so knowledge checks the certificate for the entry's `server_name` (`host.containers.internal`). Knowledge also refuses any server whose URI is not the entry's `peer`, before it sends the bearer. A blank `server_name` stops start-up.

Who may connect: the provider must require a client certificate, verify it against `ca.crt`, and accept only the `knowledge` identity (`spiffe://synapse.internal/knowledge`). Every container on the `offline` network can reach `ground-relay`, and every stack client holds a certificate from the same CA. The bearer is a second check, not the first.

**Renewal.** The certificate renewer (`scripts/pki.py watch`, the same process that renews every other identity) renews it inside the 8 h window and rewrites the files in place. It does not restart or signal the provider. Synapse's own servers reload every 30 s. The provider must reload the files or be restarted after each renewal, or knowledge fails the handshake and tries the route's next provider, or answers 503. The leaf lifetime on this machine is 336 h; the CA rolls about every 90 days (next about 2027-01-17), and a roll re-issues this leaf like the rest.

## Run it from the host

A run on the host, such as the knowledge answer gate (`scripts/eval_gate.py`, see [testing](../4-testing.md#knowledge-answer-gate)), cannot use `deploy/grounding.toml`: `ground-relay` is a container name. `deploy/grounding.host.toml` has the same providers and routes, reached at `https://127.0.0.1:8720`.

```
KNOWLEDGE_GROUNDING_FILE=deploy/grounding.host.toml TLS_CLIENT_DIR="$PWD/.pki/live/knowledge-client" \
  .venv/bin/python scripts/eval_gate.py --set tune
```

| Setting | Value | Why |
|---|---|---|
| `url` | `https://127.0.0.1:8720` | the provider's own port, no relay |
| `server_name` | `host.containers.internal` | the name the client checks on the provider's certificate |
| `peer` | `ground-provider` | the URI the provider must hold |
| `secret_file` | `.secrets/knowledge/ground_token` | the bearer knowledge sends; a relative path is read from the repo root |
| `TLS_CLIENT_DIR` | `.pki/live/knowledge-client` | the provider accepts only the `knowledge` identity |

Run it from the main checkout: `.pki` and `.secrets` live there, not in a worktree. A test keeps the host file's providers and routes equal to the shipped file's, apart from `url` and `secret_file`.

## Add a provider

The routing is config. Four other steps are not, and each is a small edit to a tracked file:

| Step | Where | Config or code |
|---|---|---|
| A `[providers.<name>]` entry and a `[[route]]` that names it | `deploy/grounding.toml`, and its host twin `deploy/grounding.host.toml` | Config. Restart knowledge. |
| A certificate identity for the provider, with a server certificate | `synapse/pki/spec.py` (last in `IDENTITIES`), then `scripts/pki.py renew` | Code. A name the CA does not yet permit needs a CA roll. |
| One more `EGRESS_FORWARD` entry for its host port, for example `8720=host.containers.internal:8720,8721=host.containers.internal:8721` | `ground-relay` in `deploy/compose.mtls.yaml` | Compose edit. |
| Its own bearer: a compose secret, mounted into knowledge, and a token file the script makes | `deploy/compose.yaml` and `scripts/stack.sh` | Compose and script edit. Pointing two entries at one `secret_file` shares one bearer. |

## Where it sits

The worker still calls `POST /search` with its `KNOWLEDGE_TIMEOUT_S` timeout. The service checks the call state, then asks the provider layer (`synapse/knowledge/ground/`). The worker, `KnowledgeCheck` and the tier from call state do not change.

- Labels sent: `public`, plus `verified` for a verified call, plus `agent:<agent>` when call state names an agent. The label is access, so it never comes from a header. The route and the per-agent settings come from the call-state agent too: with none, the default route and the shared settings serve, and an `X-Synapse-Agent` header changes nothing. A document scoped to one agent must carry that label.
- Evidence becomes a `Passage`. Its id is prefixed with the provider's declared name. The service returns it in the usual `/search` shape.
- The budget is `KNOWLEDGE_TIMEOUT_S` less 0.2 s, less the time the call-state check took (tested). Each provider of the route takes what is left of it, up to its own `timeout_s`.

## What each outcome does

| Provider answer | Synapse does |
|---|---|
| found | Maps the evidence. The model writes the reply and `KnowledgeCheck` checks it. |
| none | Final: the refusal line. No retry, no fallback, no other route. Unknown or malformed reasons count as none. |
| none with reason `deadline` or `step_limit` | Unavailable. It says nothing about the documents. |
| 5xx, 429, timeout, transport error, bad body | Unavailable. The log code says which: `tls` (handshake, name or identity pin failed: fix the certificate), `closed` (the provider dropped the connection before answering; TLS 1.3 shows a client certificate it refused this way), `transport` (other), `json` or `schema` (the body), `config_tls` (the client certificate files are missing or unreadable: fix the stack, logged at error), `error` (any other exception inside Synapse: logged at error with its type only, counted on the breaker, the next provider is asked). |
| Evidence with a label the caller may not read, a bad id, a sha256 that does not match the normalised text, no date, an old edition, a duplicate id, a text over 50,000 characters, or found with no evidence | Unavailable. |
| 401, 404, 422 and other 4xx | A config error: our request was refused. Logged at error level, code `config_http_<status>`. It moves to the next fallback like an outage and is never cached. |

Unavailable moves to the route's next fallback. The `/search` log line and span carry `served=<provider name or cache>` and `provider_error=<code of the first failure>`, so a hidden outage still shows. When the last provider of the route is unavailable, the service answers 503, and the worker says its "search is down" line, which is not the refusal line.

## Failure handling

- **Capabilities.** The provider's capabilities must load before any evidence is accepted, and refresh every 5 s, in the background. A provider that is not `quotable`, not contract 0.x, or has no valid name is not used. Tags go only if it declares them.
- **Query limit.** A query over the provider's `limits.max_query_chars` is refused locally, never cut. A provider that declares none gets `default_max_query_chars`. The refusal is final: `/search` answers 422 `query too long`, no fallback is asked, the breaker is untouched and it is not logged as an outage. The worker already cuts its query at 300 characters. `/search` itself refuses a question over 2000 characters (`OUTER_QUERY_CHARS`), and its body cap is derived from that one number, so wide characters never hit the byte cap first.
- **Breaker.** Three failures in a row skip the provider for 10 s, then one probe goes through. A 429 with `Retry-After` skips it for that long (at most 30 s).
- **Start.** Nothing contacts the provider at start. A provider that is down leaves the service degraded, not stopped.
- **Deadline.** One wall-clock budget covers connect, send and the body. The body is capped at 1 MiB and must not be compressed.

## Cache

The layer keeps found and none answers for 60 s. The key is the serving provider's name, its index version, labels, edition date, the tags sent, top_k and the normalised question. Unavailable and config errors are never kept. Each provider of the route is looked up in turn, so a fallback's cached answer can serve while the primary is down.

The capabilities refresh also reads the provider's `index_version`, and a new version is a new key. A document the provider withdrew leaves within about 5 s if the version changes, and within 60 s if the provider does not change it. Nothing flushes the cache early.

## Documents

The console Documents pages keep the approved source. Approve moves a draft into the approved folder (`KNOWLEDGE_APPROVED`). Withdraw moves it to the withdrawn folder. An edition does both in one step.

Synapse does not search these files and has no ingest client. Provider ingestion is not connected yet: approve and withdraw change only Synapse's approved set, and the console says callers may not find (or may still find) the document. The planned path is a provider ingest interface that the console Documents actions call.

The bank's own documents (the mounted folder that `scripts/seed knowledge` fills, which the Documents pages also list) are listed the same way.

## Not in the first cut

- No `as_of` on `/search`: a provider serves current editions only.
- The provider's draft answer is ignored.
- `gate_score` on this path is synthetic (1.0, or the gate when the provider says low confidence). Do not read it as a similarity score. Nothing marks it in the console yet.
