# Grounding providers

The knowledge service can ask an outside provider for evidence instead of its own index. The provider speaks `POST /v1/ground` (contract v0.1, a draft). This page says what Synapse sends, what it accepts and what happens when the provider fails. It is off by default.

## Turn it on

| Variable | Meaning |
|---|---|
| `KNOWLEDGE_GROUND_URL` | Provider base URL. Unset: the service works as before. |
| `KNOWLEDGE_GROUND_TOKEN_FILE` | File with the bearer token (mode 600). Required when the URL is set. |
| `KNOWLEDGE_GROUND_FALLBACK` | `builtin` (default while we migrate) or `none`. |

An https URL gets mutual TLS like every other service call. Plain http is refused when `SYNAPSE_REQUIRE_TLS=1`.

## Where it sits

The worker still calls `POST /search` with its 2.5 s timeout. The service checks the call state, then asks the provider layer (`synapse/knowledge/ground/`). The worker, `KnowledgeCheck` and the tier from call state do not change.

- The tier becomes labels: unverified is `public`, verified is `public` and `verified`.
- Evidence becomes a `Passage`. The service returns it in the usual `/search` shape.
- The time left after the call-state check is the provider's deadline. 0.4 s is kept for the fallback.

## What each outcome does

| Provider answer | Synapse does |
|---|---|
| found | Maps the evidence. The model writes the reply and `KnowledgeCheck` checks it. |
| none | Final: the refusal line. No retry, no fallback. Unknown reasons count as none. |
| none with reason `deadline` or `step_limit` | Unavailable. It says nothing about the documents. |
| 5xx, 429, timeout, transport error, bad body, other 4xx | Unavailable. |
| Evidence with a label the caller may not read, a sha256 that does not match, no date, an old edition, or found with no evidence | Unavailable. |

Unavailable goes to the built-in search when the fallback is on. The `/search` log line and span then carry `served=builtin` and `provider_error=<code>`, so a hidden outage still shows. Without it the service answers 503, and the worker says its "search is down" line, which is not the refusal line.

## Failure handling

- **Breaker.** Three failures in a row skip the provider for 10 s, then one probe goes through. A 429 with `Retry-After` skips it for that long (at most 30 s).
- **Start.** Nothing contacts the provider at start. A provider that is down leaves the service degraded, not stopped.
- **Deadline.** One wall-clock budget covers connect, send and the body, so a slow drip cannot outlast it.
- **Capabilities.** Fetched in the background. Tags go to the provider only if it declares them. A provider that is not `quotable` or not contract 0.x is not used.

## Cache

The layer keeps found and none answers for 60 s. The key is provider, index version, labels, edition date, topic tags, top_k and the normalised question. Unavailable and fallback answers are never kept. The semantic answer cache (`cache.py`) is not used on this path: it needs the built-in embedder.

## Not in the first cut

- No `as_of` on `/search`: a provider serves current editions only.
- Per-agent scope has no contract field, so a provider cannot narrow by agent. The built-in fallback still does.
- The provider's draft answer is ignored.

## Tests

`tests/test_ground_provider.py` runs the client and router against a fake provider on an ephemeral port. `tests/test_ground_service.py` drives the service and the worker's own client.
