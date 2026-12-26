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
max_evidence_chars = 1280                             # optional; the evidence budget, sent only if the provider declares supports.evidence_budget

[[route]]
scope = ["support"]       # optional: the call's agent
tags = ["cards"]          # optional: a question needs all its tags in this list (see "Modes and routes")
name = "cards"            # optional with one route, required with more: logged as route=
primary = "citetrail"
fallback = ["citesearch"] # optional, at most 3, in order

[[route]]                 # the default: no scope, no tags, last
primary = "citetrail"
```

- The first route that matches, in file order, serves the question. A scope that no route names goes to the default route. A route with both `scope` and `tags` needs both to match. A tag route matches only when all the question's tags are in the route's `tags`.
- Inside a route, only Unavailable moves to the next fallback. A none from a provider is final: no other provider is asked, in this route or any other. Answers are never merged.
- A provider has one client, one breaker and one capabilities state, shared by every route that names it.
- `KNOWLEDGE_TIMEOUT_S` is the overall budget of one search. The deadline of one provider is the smaller of its `timeout_s` and what is left of that budget (less 0.2 s for the reply, the call-state check's time and the client's 0.1 s grace). The `deadline_ms` in the request is 0.5 s under the client's wait (never under half of it), so a provider's own `deadline` decline arrives before the client times out. A `timeout_s` above `KNOWLEDGE_TIMEOUT_S` less 0.3 s is clamped at start, with a warning in the log. The default, in code and in compose, is 6.5, so the shipped `timeout_s = 5.0` for citetrail is reachable on the stack and on the host. The floor of `KNOWLEDGE_TIMEOUT_S` is 0.5. A follow-up line may send two searches, one after the other; together they stay inside one budget (`PREFETCH_BUDGET`, 0.5 s over `KNOWLEDGE_TIMEOUT_S`). The worker sends each `/search` a `budget_ms` of what is left (the service uses it, less the reply hop, when it is under its own budget), and sends no second search when under 0.5 s is left: the turn then declines as slow. A search begun before the turn needs it (the transcript's, the one begun at the commit, a hand-off's) carries `speculative: true`: when the provider's slot (`limits.max_concurrency`) is taken it is refused at once as `busy`, with no breaker or Retry-After effect and no fallback, and the turn sends its own search, which queues for the slot. A `/search` whose client disconnects is cancelled, so it frees its slot at once. A breaker probe whose caller left before its own wait (`budget_ms`, less `CALLER_GONE_MARGIN_S`, 0.2 s) frees the next probe at once; a disconnect at that wait is a timeout and keeps the cooldown.
- The caller hears silence while a search runs: the rotating filler at `SPEECH_FILLER_DELAY` (with `SPEECH_KNOWLEDGE_ACK=1`, one short ack ("Let me check.") at 0.8 s, `SPEECH_ACK_DELAY`, instead), then nothing until the answer arrives or the budget ends, up to about 6.5 s on the stack. Then the search-down line plays ("That is taking longer than I expected." for a deadline, timeout or busy decline, else "I can't reach that information right now."), followed by the offer to pass the question to a person when the call can escalate (a yes escalates). Keep the provider's real latency well under the budget. Each turn records its longest silence after a filler as `synapse.turn.latency.filler_silence` and the `filler_silence` stage of `synapse.turn.stage`.
- An https URL gets mutual TLS like every other service call. Plain http is refused when `SYNAPSE_REQUIRE_TLS=1` or `TLS_CLIENT_DIR` is set, so the bearer and the question never cross a TLS stack in cleartext. Plain http is for a stack with neither (tests and a local run).

**Start.** A route whose providers' `timeout_s` plus a 0.1 s grace each add up to more than the search budget (6.3 s by default) stops the service, naming the route. A route that names a provider with `speaks = false` stops it too. No file, no providers, no default route, an unknown `peer` (it must be a stack identity with a server certificate in `synapse/pki/spec.py`), an https entry on a stack with no client certificates, or a plain http URL under `SYNAPSE_REQUIRE_TLS=1` or with `TLS_CLIENT_DIR` set stops the service. The message is one line naming the file and the entry, never a value. A provider that is merely down at start leaves the service degraded, not stopped.

## Modes and routes

A route is a knowledge type. One route picks both the providers a document is sent to and the chain a question asks. Moving a type to another provider is a config edit and a restart.

| Key | Where | Default | Meaning |
|---|---|---|---|
| `mode` | top level | `routed` | `routed` uses the route table. `single` sends every question to one provider and ignores the routes |
| `single` | top level | none | The provider for `mode = "single"`. It must exist and speak. Set with `routed`, it stops the start |
| `name` | route | none | Logged as `route=` on the search line. Required once there are two routes, and unique |
| `speaks` | provider | `true` | `false` means no route may name it, as primary or fallback. The design says `false`; `true` keeps today's files working |
| `judges` | provider | `false` | `true`: its none is final. `false`: it has a score gate only, and the evidence rules below apply. Set it on a provider that judges relevance itself (citetrail). A route with no judging provider in its chain stops the start in `routed` mode, so a file that forgets it fails loudly. `single` is not checked: it may name a score-gate provider for a measurement run, and the start logs an error (`single names a provider that does not judge: measurement only`) |
| `verify_evidence` | top level | `log` | `off`, `log` or `enforce`. Whether each evidence item must be part of the host's approved text. See Evidence rules |
| `breaker_threshold` | provider | 3 | Failures in a row that open its breaker |
| `breaker_cooldown_s` | provider | 10.0 | Seconds it stays open before one probe |
| `busy_wait` | provider | true | Whether a caller may wait out a short busy or shed park (at most 5 s, with 1.5 s left after it) and ask once more. Only on a route with no fallback. false: it fails at once |
| `max_evidence_chars` | provider | 1280 | Evidence budget in characters, total over all items (320 tokens at 4 characters each). Sent only to a provider whose capabilities declare `supports.evidence_budget = true`. 1 to 50000 |
| `ground_path` | provider | `/v1/ground` | Path of the ground request. Capabilities, documents and purge stay on `/v1`. A path with a scheme, host, query, dot segment or trailing slash is refused at start |
| `requires` | provider | `[]` | `supports` flags that must be true. A missing or false flag makes the entry answer `unsupported_flag`, so the route's fallback (if any) is asked |
| `store` | provider | the entry's own name | The entry that owns the documents this entry serves. Sync writes them once, through that entry. An entry on another entry's store has no write fields. Example: `deploy/grounding.okf.example.toml` |

**Evidence budget (contract v0.5).** A provider whose capabilities say `supports.evidence_budget` is true gets `max_evidence_chars` in each request. It returns evidence already sized around the verified quote, so Synapse does not trim it again: the text goes to the prompt block whole, also when an item says `exceeds_budget`. Only the 50,000-character item bound applies. Any other provider gets no budget field and its passages are trimmed to 320 tokens as before. The per-item `evidence_truncated` and `exceeds_budget` are read only from a budgeted reply; a missing or non-boolean value reads as false. The budget sent is part of the cache key, and the search log line ends `budget=<chars or -> sized=<passages>`. Synapse reads the flag, never the contract number: any `0.` contract is accepted.

**Questions.** The speaking agent's tags are the question's type. A tag route matches only when all the question's tags are in the route's `tags`. A question with an extra tag, an out-of-type tag or no tag goes to the default route.

**Documents.** A document goes to the writers of every route it shares a tag with, and always to the default route's writers. The default provider therefore holds the whole corpus and can be every type's fallback. A document that leaves a route (a tag removed, a route edited) is deleted at that provider with `reason=unrouted` on the next pass. Ids Synapse has no folder for are never touched, and a withdrawn id is never put back.

**Read-only providers.** A provider with no `write_secret_file`, or whose capabilities do not declare ingest, takes no documents. When such a provider is the primary of a route the document belongs to, the document's overall state is `read_only`, never `synced`, even when the other providers are in step. A read-only fallback does not change the state: its primary answers. A pending or failed provider still shows as pending or failed.

**Mass unroute guard.** A full pass that would unroute at least 5 documents, and more than a quarter of what the provider holds, is refused: nothing is deleted, and an error line `document.sync provider=<name> result=mass_unroute_refused` says so every pass. Withdrawals and puts still go. A wrong route table is likelier than a meant change of that size. To allow a meant one, start knowledge with `KNOWLEDGE_SYNC_ALLOW_MASS_UNROUTE=1`, and unset it after the pass. Before a restart that changes routes, run `python -m synapse.knowledge.sync.bank --dry-run`: each provider's line ends `unrouted=N`, the documents a pass would delete there.

**Evidence rules.** Every provider's evidence is checked against the host's approved document, whatever `judges` says. The document must be one the host can read, routed to that provider (the provider is named by a route the document belongs to, by scope and tags, as sync decides) and readable by the caller (the document's own audience and scope against the caller's tier and agent, not the labels the provider sends). The text must be part of the document body after the contract's normalisation (NFKC, white space collapsed) with zero-width and other format characters dropped from both sides. A quote may start or end mid-sentence, but it must start and end on a word (no cut inside a word, so `fee` is not a quote of `fees`), and it fails with `negation_in_quote` when a negation word (not, no, never, none, cannot, without, neither, nor, n't) stands earlier in its own sentence than the quote's start: a quote that drops a "not" is not a quote of that sentence. A sentence ends at `. `, `! `, `? `, a table bar or the end of a line, so a heading or a bullet is a sentence of its own and a negated heading does not reject the text under it.

**What the quote check does not prove.** There is no minimum quote length: the passing cases include "The end." and a table row, so one set blind would cut real answers. Any minimum comes from the log-mode pass-rate run (spec section 7 step 3). The negation rule is a word list, not a parse, and it has a false-reject side: a real quote that starts after a negation in the same sentence ("card with no annual fee and a long interest-free | period") fails too, so its code is kept apart (`negation_in_quote`, and the metric `synapse.knowledge.evidence.rejected`) for the pass-rate run to size. A negation far from the cut, or a qualifier after the quote's end ("unless ..."), passes (residual risk D-S11). The sha256 of the item is checked against its own text at the boundary, as before.

| `verify_evidence` | An item that fails |
|---|---|
| `off` | Nothing is read or checked |
| `log` | Kept and counted. A warning names the provider, the count and the passage ids, with a reason: `text_mismatch`, `negation_in_quote`, `not_routed`, `labels`, or `document_unavailable` (a draft, withdrawn, unknown or unreadable document). A cached answer is checked again on each hit, so a repeat reports `mismatch` too |
| `enforce` | Dropped, logged at error. Nothing left makes the provider unavailable (`unverified_evidence`), so the fallback is asked. A partly dropped answer is not cached |

A provider with `judges = false` is held to three more rules:

- Its none is unavailable (`none_unjudged`) and is not cached, so the fallback is asked. With no other provider in the route it is a none as before, still not cached. If it is the last of several, the search is unavailable: only a provider that judges can end in the refusal line.
- A found is used only when the reply itself carries a boolean `low_confidence` that is `false`. A found with `low_confidence` true or `degraded` true is unavailable (`low_unjudged`), not used and not cached. So is a found with the field absent: silence is not confidence. A null or non-boolean value is a schema failure (`schema`) that counts against the provider's breaker, so a provider that always sends it opens its breaker and is skipped (fails closed). The rule is per reply, with no capability flag. A score-gated provider must send an explicit boolean on every found to be used unaided. citemind does not yet (asked 2026-12-23: it sends the field only when true), and citesearch v0.2 sends none, so their found stays unused and the fallback is asked until they do.
- On a route with `tags`, an item whose document has none of the route's tags is dropped. The host's own record of the document decides, not the tags the provider sends. Nothing left is unavailable: `out_of_scope`, or `document_unavailable` when the host cannot read the documents. This rule holds in every `verify_evidence` mode, `off` too, and fails closed with no lookup wired. A route with no tags has no tag rule; the routed check above covers its scope.

**Search record.** `route` (the matched route's name, or `-`) is in the search log line, the span attribute `synapse.knowledge.route` and the `/search` reply, with `provider` and `route_why`: `tags`, `scope`, `default`, or `fallback:<code>` when the primary failed with that code. The log line also has `route_why` and `verify`. The span adds `synapse.knowledge.route_why`, `.provider_ms`, `.breaker` (closed, open or half_open) and `.verify` (ok, mismatch, dropped, cached, off, or `-`). The answer record keeps `provider`, `route` and `route_why`, and the console's answer detail shows them. `/healthz` reports `mode`. Metrics are in [observability](../ops/observability.md).

**`speaks` default.** The spec default is `false`. It is `true` here so the providers in today's files keep answering with no edit. A provider that must not answer sets `speaks = false`.

**Example: three types.** A commented block at the end of `deploy/grounding.toml` routes guides to citemind, fees to citesearch and the rest to citetrail, with citetrail as the fallback of both. A test loads it from a temporary copy.

| Route | Tags | Primary | Fallback |
|---|---|---|---|
| guides | `service` | citemind | citetrail |
| fees | `fees` | citesearch | citetrail |
| general (default) | none | citetrail | none |

The example needs citemind `timeout_s` 0.5 and citesearch 1.0. With citemind at 2.0 the guides route adds up to 7.2 s and the start is refused.

## Three sources

`deploy/grounding.three-source.toml` (in the stack) and `deploy/grounding.three-source.host.toml` (from the host, as in "Run it from the host") run citetrail, citemind and citesearch together. Guides (tag `service`) go to citemind, fees (tag `fees`) to citesearch, the rest to citetrail, which is the fallback of both. citemind `timeout_s` is 0.5 and citesearch 1.0, so each chain fits the 6.3 s budget. The sample bank already carries the tags: 8 documents are `service` and 6 are `fees`, of 34.

It is a **test config, not for production.** citemind and citesearch have `speaks = true` in it so the test can ask them. Before using it:

- Run the red team probes (planted document, injection, off topic) against each provider alone. A near-miss from a score gate is a confident, cited, wrong answer, and only the evidence check and the reply check stand in the way.
- Keep `verify_evidence = "enforce"` (set `log` only to measure the pass rate).
- Seed citemind from the sync (see "Enable the citemind fallback") and citesearch by hand from the `fees` documents. citesearch is read only here (v0.2 has no ingest).
- Each found must carry an explicit `low_confidence = false`. citemind does (since b183383) and citesearch sends no field until its score flag build runs, so citesearch questions go to citetrail after the primary's round trip until then, and the file measures the cost of asking first for fees.

Run it:

1. `scripts/stack.sh ensure-secrets`, then start the three providers on ports 8720, 8730 and 8740 and give each its bearers.
2. Stack: compose mounts `deploy/grounding.toml`, so copy the three-source file over it for the test (`git checkout deploy/grounding.toml` restores it), then `scripts/stack.sh recreate knowledge ground-relay`. Host: `KNOWLEDGE_GROUNDING_FILE=deploy/grounding.three-source.host.toml TLS_CLIENT_DIR="$PWD/.pki/live/knowledge-client" .venv/bin/python scripts/eval_gate.py --set tune --allow-fallback`.

A test loads both files, checks the budget and the route and fallback order over scripted providers. Document front matter is unchanged, so no `record_sha256` moves.

## What the three providers measured

A provider is a service that returns evidence for a question. Synapse asks providers through one contract, `POST /v1/ground`. Three providers implement it, and only citetrail answers calls today.

A separate test harness ran all three on the same 34 documents: 236 questions, 120 unanswerable and 116 answerable, one read-only pass. A false answer is an answer to an unanswerable question.

| | citetrail | citemind | citesearch |
|---|---|---|---|
| False answers (of 120) | 8 to 11 | 33 | 2 |
| Correct (of 116) | 92 to 95 | 83 | 25 |
| Median latency, provider alone | about 2.1 s | 12 ms | 59 ms |
| Past-period correct (of 9) | 8 | 1 | 0 (declines unless the request sends `as_of` or `include_superseded`) |
| Uses a model | yes | no | no |
| Contract version | 0.6 | 0.6 | 0.6 |

citetrail answers best. citemind is fast but wrong about 3 times as often. citesearch almost never gives a false answer but declines 78% of answerable questions.

Route options:

- **citetrail only (shipped).** An outage plays the "search is down" line. No extra false answers.
- **All three chained.** Not recommended: a fallback's false answers reach callers.
- **citetrail plus one fallback.** Not built. A test with citetrail forced down found a small gain: 24 to 28 more answers of 116 during an outage.

In that test Synapse kept a fallback answer only when the provider said it was confident and the evidence came from an approved document. Every other answer became the "search is down" line.

| Fallback | Answerable questions answered (of 116) | False answers (of 120) | Searches that became "search is down" (of 236) |
|---|---|---|---|
| citemind | 28 | 1 | 206 |
| citesearch | 24 | 2 | 209 |

## Run it on the stack

Knowledge sits on the internal `offline` network and cannot reach the host. `deploy/compose.mtls.yaml` adds `ground-relay`, a forward-only relay like `stt-relay`, with one `EGRESS_FORWARD` entry per provider port. Knowledge waits for the relay to be healthy. TLS runs end to end through the relay. The url, name and token path are the `citetrail` entry of the grounding file.

Grounding is not optional. A plain-http stack (no `STACK_MTLS=1`) has no client certificates, so knowledge would stop at start. `scripts/stack.sh up` refuses first: it says `STACK_MTLS=1` is needed and starts nothing. It also refuses when `deploy/grounding.toml` does not load.

1. Start the providers on the host: citetrail on port 8720, citemind on port 8730.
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

A run on the host, such as the knowledge answer gate (`scripts/eval_gate.py`, see [testing](../4-testing.md#knowledge-answer-gate)), cannot use `deploy/grounding.toml`: `ground-relay` is a container name. `deploy/grounding.host.toml` has the same providers and routes, reached at `https://127.0.0.1:8720` (citetrail) and `https://127.0.0.1:8730` (citemind). The answer gate asks only the primaries of the routes for their capabilities, and builds no fallback (`--allow-fallback` changes that).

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
| `write_secret_file` | `.secrets/knowledge/ground_write_token` | the write bearer, read from the repo root |
| `write_tls_dir` | `.pki/live/knowledge-ingest-client` | the certificate writes present, read from the repo root |

The answer gate only searches, so it does not read the two write fields: a host file whose write token or certificate is not there yet does not stop it. A run that writes does read them and refuses, naming the entry, when they point nowhere. That is the bank script on the host: `KNOWLEDGE_GROUNDING_FILE=deploy/grounding.host.toml TLS_CLIENT_DIR="$PWD/.pki/live/knowledge-client" .venv/bin/python -m synapse.knowledge.sync.bank --dry-run` (`--dry-run` lists what each provider holds and sends nothing).

Run it from the main checkout: `.pki` and `.secrets` live there, not in a worktree. A test keeps the host file's providers and routes equal to the shipped file's, apart from `url` and `secret_file`.

## Add a provider

Shipped: `citetrail` (port 8720, a model behind it, about 2 s), `citemind` (port 8730, no model, a dense score only, so it answers in milliseconds) and `citesearch` (off; port 8740 is forwarded by the relay and its two bearers are made, but no entry is enabled). The default route names citetrail alone. Knowledge builds only the providers a route names, so citemind and citesearch need none of their files until a route uses them. Both live providers share the `ground-relay` container, the `ground-provider` identity and the `knowledge-ingest` write certificate. `citesearch` has its own server identity, `ground-provider-citesearch` (below).

### Steps

| Step | Where | Kind |
|---|---|---|
| A `[providers.<name>]` entry, and the name in a route | `deploy/grounding.toml` and `deploy/grounding.host.toml` | Config. Restart knowledge. |
| One more `EGRESS_FORWARD` entry for its host port | `ground-relay` in `deploy/compose.mtls.yaml` | Compose edit. |
| Two bearers (read, write): two compose secrets mounted into knowledge, and a script function that makes the files | `deploy/compose.yaml`, `scripts/stack.sh` (copy `ensure_knowledge_citemind_tokens`) | Compose and script edit. |
| A certificate identity of its own | `synapse/pki/spec.py`, then `scripts/pki.py renew` | Only when it must not share a key with another provider. A new identity that reuses names the CA already permits (`host.containers.internal`, `127.0.0.1`) needs no CA roll. A new DNS name or IP does. |

No code in `synapse/` changes. Sharing the `ground-provider` identity means two providers hold one server private key. A leak from either host process means renewing `ground-provider` for both, and either could pose as the other to knowledge. That is fine for providers the owner runs on one host. Give a provider its own identity when it runs elsewhere.

### citesearch's own identity

`ground-provider-citesearch` (server only) carries the same names as `ground-provider` (`host.containers.internal`, `127.0.0.1`) and its own URI, `spiffe://synapse.internal/ground-provider-citesearch`. Its entry sets `peer = "ground-provider-citesearch"`, so knowledge refuses citetrail's certificate on port 8740 and citesearch's on 8720 before it sends a bearer. The CA already permits both names, so no CA roll is needed: its name constraints list DNS names and IPs only, not URIs.

Issue it with `.venv/bin/python scripts/pki.py renew` (it writes only what is missing or due). The provider reads `.pki/live/ground-provider-citesearch-server` (`tls.crt`, `tls.key`, `ca.crt`), and the renewer renews it like every other leaf. Reload or restart citesearch after each renewal, as for any provider.

### Turn on citesearch

1. Remove the `#` signs from its block in both grounding files. Start it on port 8740 (it listens on 8000 until told).
2. The relay forward (`EGRESS_FORWARD`) and the two bearers (`ensure_knowledge_citesearch_tokens`, mounted into knowledge) are already there. Give the provider the two values in `.secrets/knowledge/citesearch_token` and `citesearch_write_token`. The write token is created ahead of citesearch ingest (v0.3+); v0.2 has no ingest and does not use it.
3. Seed it and check it as below, then name it in a route's `fallback`, then recreate knowledge and `ground-relay`.

A test turns the block on in a temporary copy and loads it, so a block that stops loading fails the suite. To try all three at once, see "Three sources".

### Enable the citemind fallback

citemind starts empty, and an empty index answers none. A none is final and is cached for 60 s, so an empty citemind as a fallback turns "search is down" into a refusal for a question the bank answers. The route therefore ships with the fallback line commented out: `# fallback = ["citemind"]`. Enable it in this order:

1. Start citemind on port 8730 and give it the two values in `.secrets/knowledge/citemind_token` and `citemind_write_token`.
2. Seed it from the host. Copy `deploy/grounding.host.toml` and change the route to `primary = "citemind"` alone, so nothing is sent to citetrail. Point `KNOWLEDGE_DOCS` at the corpus the service serves, `results/stack/knowledge/docs` (the host's default is `seed/sample-bank/knowledge/docs`, which can differ): `KNOWLEDGE_DOCS="$PWD/results/stack/knowledge/docs" KNOWLEDGE_GROUNDING_FILE=<copy> TLS_CLIENT_DIR="$PWD/.pki/live/knowledge-client" .venv/bin/python -m synapse.knowledge.sync.bank`. The host sees the bank folder only, not documents approved in the console.
3. Check with the same command plus `--dry-run`. The output must have a `citemind:` line (it appears only when citemind's capabilities loaded and declare ingest), with `pending=0 failed=0` and `synced` equal to `wanted`. Any other result: do not enable.
4. Set citemind's `timeout_s` to 1.0 or less: citetrail's 5.1 s plus citemind's must fit the 6.3 s budget, or the start is refused. Uncomment the line in `deploy/grounding.toml` and `deploy/grounding.host.toml`, then `scripts/stack.sh recreate knowledge ground-relay`. The relay must be recreated too: without it port 8730 is not forwarded and citemind fails as unavailable. Do this in a quiet window. The relay recreate drops knowledge's open connections for a few seconds, searches in that time say "search is down", and three failures in a row open citetrail's breaker for 10 s.
5. Run `scripts/stack.sh ingest-bank`. It must exit 0. It syncs the service's own view, including documents approved in the console, to citemind.

citemind's capabilities load on its first fallback call, not at start. That call spends up to about 0.5 s of citemind's 1.1 s deadline on them, and a failed load keeps citemind unusable for 10 s. Step 3 proves they load, so the cost is paid once.

The answer gate (`scripts/eval_gate.py`) grades one provider. Without `--allow-fallback` it builds no fallback, so none can answer; that is the protection. It also aborts if a non-primary answer ever arrives, as a second guard. `--allow-fallback` lets fallbacks answer, is refused for `--set heldout`, and is for tuning only. Every run prints `answered by {...}` on the `gate:` line, and a cached answer counts as the provider that gave it. The `answered_by` field is also in the `--json` file.

### Order and latency

With the line enabled, the route is `primary = "citetrail"`, `fallback = ["citemind"]`. Only Unavailable moves on, so citemind is asked after citetrail has failed. Numbers use the default `KNOWLEDGE_TIMEOUT_S` 6.5: the search budget is 6.3 s. The client waits a provider's deadline plus the 0.1 s grace, so a hung citetrail takes 5.1 s and citemind's deadline is then 6.3 − 5.1 − 0.1 = 1.1 s.

| Route | Citetrail healthy | Citetrail hung | Citetrail refuses the connection |
|---|---|---|---|
| citetrail only (shipped) | about 2 s | 5.1 s, then "search is down" | milliseconds, then "search is down" |
| citetrail then citemind | about 2 s | 5.1 s, then citemind in milliseconds; never past 6.3 s | milliseconds, then citemind |
| citemind then citetrail | milliseconds | citemind down: citetrail, about 2 s | milliseconds |

The last row is only a route order you could write. A none from citemind is final, so citetrail is never asked: a thin citemind index gives false refusals.

- The first three calls of a hang each wait 5.1 s. The breaker opens after three failures in a row, for 10 s, then one probe goes through. Later calls skip citetrail and wait only for citemind.
- A lower `timeout_s` on citetrail cuts the worst wait directly, at the price of failing slow answers. Set it from citetrail's p95, not its p50.
- A route can differ by scope or tag: put a `[[route]]` with `scope` before the default, for an agent that needs the fast provider first.

**Hedged request (not built).** The router has no hedge: it asks one provider at a time. A hedge would ask citemind after a delay of about 2.5 s (just above citetrail's p50) while citetrail is still running, and use the first answer. Worst wait for a hung citetrail would fall from about 5.1 s to about 2.5 s plus citemind's time. It needs new rules first: a hedged none must not win over a primary that is still working (none is final), two providers' answers are never merged, the cache key and the breaker need a rule for the loser that is cancelled, and every slow call then also costs a citemind query. This is a design proposal, not a feature.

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
| none with reason `deadline` or `step_limit` | Unavailable. It says nothing about the documents. A `deadline` decline does not count on the breaker (the provider answered); `step_limit` does. A client `timeout` counts. |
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

The capabilities refresh also reads the provider's `index_version`, and a new version is a new key. A document the provider withdrew leaves within about 5 s if the version changes, and within 60 s if the provider does not change it. Nothing flushes the cache early. The host checks a hit against its documents again (withdrawn, no longer approved, changed text, scope), so a document changed in place is not served from the cache; an entry that no longer holds is dropped and the provider is asked again. A `judges = false` provider's none is never cached (rule above), so a repeat question asks it again each time: its cost is bounded by its `timeout_s`, which the start check sums with the fallbacks' inside the search budget.

## Documents

The console Documents pages keep the approved source. Approve moves a draft into the approved folder (`KNOWLEDGE_APPROVED`). Withdraw moves it to the withdrawn folder. An edition does both in one step.

Synapse does not search these files. A provider that takes documents holds them, and Synapse keeps that provider in step. The console Documents pages list the bank's own documents (the mounted folder that `scripts/seed knowledge` fills) too. Those show "Built in, not tracked here": the bank script sends them (below), and the service does not track what it sent.

### Providers view and the OKF v2 option

The Documents page ends with a read-only Knowledge providers table. It reads `GET /documents/_providers` on the knowledge service.

| Item | Value |
|---|---|
| Knowledge route | `GET /documents/_providers`. Console identity only, with the documents bearer (`KNOWLEDGE_WRITE_TOKEN_FILE`) |
| Console route | `GET /api/documents/_providers`, permission `document.read`. Masked; an unknown key is dropped, a bad value is one fixed 503 |
| `providers[]` | `name`, `ground_path`, `store`, `requires[]` (`flag`, `state`), `health`, `breaker` for each entry the service built |
| `requires[].state` | `met` or `unmet` from the last capabilities fetch. `unknown` when that fetch failed: never `met` |
| `health` | `ok`, `unusable` (loaded, but a required flag, the contract or provenance rules it out) or `unreachable` (the last fetch failed) |
| `ingest_formats` | `["okf_v2"]` when the upload gate below would pass, else `[]` |
| Refresh | A fetch older than 5 s is made again, once for all callers, and runs on if the caller leaves. While none has loaded, a retry waits 10 s, the search path's own pace |

No URL, token, peer, secret path or raw capabilities leave the service.

**The OKF v2 upload gate.** The upload form offers OKF v2 only when an entry that requires `okf_nav` is usable on capabilities fetched in the last 5 s. Names and contract numbers play no part. The upload fetches again where due. Otherwise `format = "okf_v2"` is refused with 422 `okf unavailable`. The shipped `deploy/grounding.toml` has no such entry, so the form is unchanged. The option marks the knowledge source as served over the OKF v2 navigation path. It does not change what is stored. OKF upload checks come in phase 4.

## Document sync

A provider takes documents only when its capabilities say `supports.ingest` is true and the grounding file gives it a `write_secret_file`. Any other provider is read only: the console says so and sends nothing.

| Step | What happens |
|---|---|
| Approve or withdraw | The folder move commits and the pending outbox row is written together, under the document lock. The lock is then released and Synapse makes one try at each provider, for at most 3 s in all. An approval never fails because a provider is down or slow: it returns 200 with sync state `pending`, and a worker or the next pass finishes the job. |
| Outbox | A SQLite file (`<data>/sync/ingest.db`, mode 600). One row per document and provider with the state, the fixed error code, the attempt count and the next try. It holds no text. |
| Retry | Backoff doubles up to 300 s. A `Retry-After` (seconds or an HTTP date) is honoured up to 300 s. A refused document is tried again after an hour. A credential fault pauses the provider's writes for 60 s and alerts once. An async provider that keeps a record pending for 15 minutes fails it with code `pending_timeout`. |
| Reconciler | At start and every 30 s Synapse lists each provider's documents and diffs them with the folders. It puts what is missing or stale, deletes what is withdrawn, and never puts a withdrawn id back. Ids it does not know are counted and left alone. A list longer than the page cap (at least 100 pages, more when the provider declares a large `max_documents`) makes that provider `incomplete`: drift there is not repaired. See **Incomplete reconciler** below. |
| Routing | A document goes to the providers of every route it shares a tag with, and of the default route (see "Modes and routes"). A live document at a provider off the route gets `DELETE reason=unrouted` (nothing is kept, the id may come back). A withdrawn document at such a provider gets `DELETE reason=withdrawn`, so it keeps a final tombstone like any withdrawal, and no old provider keeps the text. |
| Order after an outage | A pass sends all DELETEs before any PUT. Inside each group the order is by document id, and one document has one action per pass, so a withdrawal never waits behind new approvals. |

**Locks.** Order, outermost first: a provider's lock, the document lock, the outbox's own lock. Nothing holds the document lock during provider I/O, so approve, withdraw, the list and the detail never wait on a provider. A pass reads the folders inside the provider's lock. Before it writes a row or sends, it checks that no commit has touched that document since (an epoch counter), and every outbox result is compare-and-set on the row's op and record hash. A slow old put therefore never overwrites or outlives a withdrawal.

The folders are the truth, so a crash between the local commit and the outbox write loses nothing: the next pass sends it.

**Write side.** The write client uses the same mTLS transport, pinned server identity and timeout as the read client, with its own token (`write_secret_file`, never equal to the read token), its own breaker and its own client certificate. Writes carry the record hash of contract v0.3 (rule I2). A 409 is read back from the provider and compared before it is called a conflict. A tombstone under an approved id is a conflict a person decides. The document `document_id_pattern` of a provider is enforced by the provider's own dry run, not compiled here.

**Write identity.** A provider that requires a token for ingest also lists, by SPIFFE name, who may write (citetrail: `--tls-ingest-san`, and the same name may not be in `--tls-client-san`). Reads present `spiffe://synapse.internal/knowledge`. Writes present `spiffe://synapse.internal/knowledge-ingest`, a client-only identity in `synapse/pki/spec.py` with the same lifetime and name rules as the others. `scripts/pki.py renew` (and `watch`) issue it into `.pki/live/knowledge-ingest-client/` (`tls.key` mode 600), and compose mounts that folder read-only into knowledge alone, at `/run/synapse/tls/ingest`. The entry names it with `write_tls_dir`. Start-up stops, naming the entry, when an https entry with a write token has no `write_tls_dir`, when the folder lacks `tls.crt`, `tls.key` or `ca.crt`, or when its certificate or key equals the read identity's, or when its certificate's URI SAN is anything but `spiffe://synapse.internal/knowledge-ingest` (an older read certificate fails here), or when `tls.key` can be read by anyone but its owner (mode 600 or stricter). No read ever presents the ingest certificate and no write the read one. A CA made before this identity existed signs it without a CA roll. Existing stacks need one `scripts/pki.py renew` before knowledge restarts.

**Dry run at upload.** Upload checks the provider limits locally (`reserved_ids`, `max_document_bytes`, the audience label) and then sends the provider a `dry_run` PUT. A document the provider would refuse is rejected at once with a 422, so no human approves it.

**Withdrawal check.** The router drops any evidence whose `document_id` is a withdrawn id, even from the cache. If every item is dropped the answer is `withdrawn_evidence` (unavailable). A screened answer is not cached. The provider's `withdrawn_index_version` is kept in the outbox row.

**Console.** Every document row carries `sync`: a state (`synced`, `pending`, `failed`, `read_only`, `none`) and one entry per provider with a fixed code and the index version. The listed `sha256` (and the prefix in the `document.approve` and `document.withdraw` audit rows) is the hash of the body that is PUT. Since this change it no longer moves on an approval, a retag or an audience change, and rows written before it hashed the whole file, so one document has two prefixes across the change. A change to labels, tags or the approver shows in the record hash: it is the `fingerprint` of the sync and the `sha` of every `document.sync` row. Approve and withdraw write one `document.sync` audit row per provider: ids, a state word and a fixed code, never text. A pending sync is recorded with outcome `pending`, never `success`.

**Audit trail of the outcome.** The knowledge service has no audit key, so the outbox database keeps a hash-chained `events` table: one row per terminal outcome (`delivered`, `withdrawn_verified` with the provider's `withdrawn_index_version`, `unrouted`, `failed`), written in the same transaction as the row it describes. The console polls `GET /documents/_sync/log` every 60 s, writes one `document.sync` row per event (actor `knowledge-sync`, resource with ids, a hash prefix, the version, the event number and a chain hash prefix) and then acknowledges with `POST /documents/_sync/ack`. A crash can write a row twice (the event number tells), never lose one. An auditor answers "when did the withdrawal reach provider X" from the row's own time. `GET /documents/_sync/log?verify=true` checks the chain. The chain is unkeyed: it shows an edited or removed row against the console's copy of the hashes, not a rewrite of the whole database. A signed log needs a knowledge audit key (see the report).

**Incomplete reconciler.** The knowledge service has no metrics path, and this feature does not add one. An `incomplete` provider is visible in three places, each covered by a test:

- An error log line from `synapse.knowledge.sync`: `document.sync provider=<name> list failed code=too_many_pages reconciler=incomplete`. Alert on it in the log pipeline.
- The `reconciler` field of `GET /documents` (`{"<provider>": "ok" | "incomplete" | "unreachable" | "starting"}`).
- A warning banner at the top of the console document list, built from that field.

**Log integrity and retention.** The console checks every page of the sync log before it writes a row. The event numbers must run on from the last acknowledged one with no gap, and each hash must link to the one before (the service sends `prev_seq` and `prev_hash` for the anchor). The last verified event (number and hash) is kept in `documents-sync-anchor.json` in the console data directory, so the first batch after a console restart must link to it as well. An unreadable anchor file stops the drain the same way. On a gap or a changed link the drain writes and acknowledges nothing, logs `documents_sync_log_broken` at error level, and the console list shows a red banner. The drain stays stopped until the console restarts. `POST /documents/_sync/ack` refuses a number past the newest event with 409, so one bad call cannot skip future events. The engine deletes events that are acknowledged and older than `KNOWLEDGE_SYNC_EVENT_RETENTION_DAYS` (default 30, from 1 to 3650). It keeps the last deleted event's number and hash as the chain anchor, so `verify` and the numbering carry on.

**Where the chain can be trusted.** The console audit rows that the drain writes are only as strong as the console audit. With the default `JsonlAudit` file the chain is demo-only: anyone who can write that file or the knowledge database can rewrite both. Tamper detection needs the HMAC audit chain: set `TOOLS_AUDIT_DIR` and `TOOLS_AUDIT_KEY_DIR` (the key directory is separate from the data directory and held by the audit writer only). Without them, do not present the sync trail as tamper evident.

**Bank documents.** `python -m synapse.knowledge.sync.bank [--dry-run]` puts the bank folder to every provider that takes documents, through the same client. It prints counts per provider and exits 1 while any document is left. **Editions.** A bank file whose front matter says `superseded_by: X` is replaced by X, and by X's final edition if X names another (a chain). The link is honoured only when X is a readable document in the same folder with a later `effective_date`. A cycle, a link to an edition that is not later, and a link across folders (bank to upload, or back) are refused: the script prints `edition link refused: <id> <code>`, logs an error, withdraws nothing, leaves both files plain puts and exits 1. The old file is never put. The final edition is put once with `supersedes` listing every id it replaces (front matter, plus the withdrawal sidecar of a console edition), and the provider withdraws them in the same swap (contract I4, a chain included). A tombstone is final (I3), so a withdrawal from a front-matter link is sent only after review: `--dry-run` and the counts print `withdraws=N <ids>` per provider, and a real run that would withdraw an id the provider does not hold withdrawn yet is refused unless `KNOWLEDGE_SYNC_ALLOW_SUPERSEDE=1` is set. A refusal holds back only that edition (or the plain delete of that id): the other documents are still put. The edition's row is recorded failed with the code `supersede_refused` (the console shows it), the run exits 1, and the error is logged once per link and change. A plain DELETE of a linked old id counts as a withdrawal too, and goes only when the new edition is confirmed in step at that provider by its `record_sha256`. Where the new edition is not routed, or the provider omits `record_sha256`, the old id is left alone and recorded as `supersede_unconfirmed` (exit 1). In the service the flag lasts as long as the process: set it at start and unset it after the pass. `compose.yaml` does not pass it to the knowledge service, so the service refuses these withdrawals unless compose is edited. The sample bank's first seed will tombstone `fees-cards-2025` and `fees-international-payments-2025`: both are final. Past-period answers about those editions wait for contract v0.4 (see below). Counts leave superseded files out of `wanted`. A provider that still holds the old edition live is repaired by one revised PUT of X (with the same allow). More replaced ids than the provider takes (its `limits.max_supersedes`, else 16; a declared 0 means none) fail that document before any PUT, code `too_many_supersedes`. `scripts/stack.sh ingest-bank` runs it in the knowledge container (it passes `KNOWLEDGE_SYNC_ALLOW_SUPERSEDE` through). `up` does not: the provider may still ingest the bank folder itself, and two writers of one id would fight over its record. Run it once the provider has stopped doing that. `up` makes the write token (`.secrets/knowledge/ground_write_token`); the provider must be given the same value.

**Supersedes per provider.** A PUT's `supersedes` withdraws the ids it names, and a provider creates a tombstone for an id it never held. So `plan()` cuts each edition's `supersedes` to the ids that provider lists as `indexed`, `pending` or `withdrawn` (a tombstone from an earlier send counts) and drops the rest from that provider's PUT. The record hash is of what is sent, so two providers with different holdings get different records and each is in step with its own. The outbox row and the console keep the unfiltered hash as the one key of the want. A linked old id the provider never held also gets no plain DELETE. The allow, the confirmed-by-hash rule, the unroute rules and `max_supersedes` apply to what is left. Only an id the provider holds needs `KNOWLEDGE_SYNC_ALLOW_SUPERSEDE`. `bank --dry-run` and the run print `<provider>: edition <id> supersedes sent=<ids> dropped=<ids>` (ids only, `-` for none). Use `Plan.wants` (what `plan()` returns), not `desired_state`, for what a provider receives: a script that sends `desired_state` records itself bypasses this and the allow. An edition already stored at a provider with the full list, for an old id it never held, differs from its filtered record and is re-put once at the next revision. Only front-matter ids are cut: a console withdrawal was approved by a person and stays in the one PUT, which tombstones it. A linked old id a provider never held gets a synced outbox row ("not held here"), not pending. A list that failed is not "holds nothing": `bank` prints `<provider>: list failed`, plans, shows and sends nothing for it, and exits 1 (dry run too). The listing is the only evidence of holding, so a lagging list drops the id. When the old id was sent and synced before, `bank` prints `<provider>: edition <id> waiting on a re-list of <ids>` and exits 1; the pass marks it not held, so the next run withdraws it (with the allow) if the list shows it again. The rule has limits. A list that keeps hiding a held old id gives exit 1 once (waiting) and exit 0 from the second run on, while the old edition is still live at the provider: that exit 0 trusts the list. Waiting fires only for ids bank itself synced, so a provider's own folder ingest never shows it. Once the list shows the id again, nothing is tombstoned without the allow. A console withdrawal still tombstones at a provider that never held the id, as on main. A failed list skips that provider in the real run too: no list retry, no plan, no send, exit 1.

**Past-period questions (decision open).** Synapse has no local passage index: no `/search` path reads the bank folder. `/search` never sends `as_of` or `include_superseded`, and contract v0.3 has no way to serve a tombstoned edition (I4: withdrawn for good, no deprecated state). So after this sync, a question about an earlier period ("what was the fee in 2025") gets passages of the current edition or no passages, never the old text. Owner decision pending: serve old editions through a contract extension (`supports.supersedes_mode`), or accept a decline for past-period questions. The answer set has 20 `past_period` questions (9 in `answers_tune`, a172 to a190) that fail `must_contain` until that is decided.

```toml
[providers.citetrail]
secret_file = "/run/secrets/knowledge_ground_token"
write_secret_file = "/run/secrets/knowledge_ground_write_token"   # a second bearer, never equal to secret_file; omit: read only
write_tls_dir = "/run/synapse/tls/ingest"   # the knowledge-ingest client certificate folder; required with an https url and a write token
```

## Past editions (contract v0.4)

A new edition can replace an old one in two ways. A provider that declares `supports.supersedes_mode = "retain"` and `supports.include_superseded` keeps the old edition, linked to its successor. Any other provider tombstones it, as before. Synapse sends the retain form only to a retain provider. The choice is made once per edition and provider: an edition a provider already holds as a tombstoning edition stays one.

**Sending.** For a retain provider the engine sends an edition in two steps. Step one is a plain PUT of the new edition (runbook v2). Step two waits until v2 and every edition it replaces (runbook v1) read `indexed`, then PUTs v2 again at the next revision with `supersedes` and `keep_superseded: true`. A refused history, for example narrower labels, then never blocks v2 itself. A replaced edition that is still `pending` holds back only step two, under the code `waiting_on_predecessor`. Step one is never held back. After 15 minutes the wait ends as a conflict (`predecessor_timeout`) for a person, and the edition is not failed.

**Decided once.** Keep or erase is decided for an edition and a provider the first time the edition is planned, and stored in the outbox (contract E20). A later capabilities change never changes it. If the provider stops retaining before step two, the edition stays plain, nothing is tombstoned, and the edition and the old edition show the conflict `retain_unsupported`. A list sent once is never sent shorter (E7), even for an id the provider no longer lists.

- The old edition is never deleted at a retain provider. The console shows it as Superseded. A plain withdrawal still deletes it and shows Withdrawn.
- The list sent is cut to the ids the provider holds, because a retain PUT of an unknown id is a 422. Once a provider holds a list, it is never shortened (the provider refuses a shorter one): the list it was last sent is stored in the outbox beside the keep decision and sent whole again, so an edited edition still gets it when its old editions are gone.
- An edition in step whose old edition the provider did not link is a conflict (`retain_not_applied`) for a person, never a delete. A `pending` edition is not a conflict yet.
- A retained edition is never withdrawn or unrouted by a route change, in any state (indexed, pending or failed): when it is no longer routed to the provider, or when its edition is not, it is left as it is and the status shows the conflict `retained_unrouted`. A retained edition is erased only by a purge: when the edition that replaced it is withdrawn or replaced in turn, it is left as history and the status shows `retained_orphaned`, for a person to restore (approve it again as a new edition), keep, or purge. A failed old edition is a conflict too (`retain_target_failed`). A provider that leaves the record hash out of its list is asked once for it; if it still gives none, the edition shows `retain_unverifiable`.
- A step-two 422 on `supersedes` (the list shows the old edition indexed before the provider can link it) is tried again at the next tick, not in an hour, for at most 15 minutes. Then the status shows the conflict `predecessor_timeout`, which stays until the old edition's state changes, on the send path too. The edition is sent the pass after the old edition is indexed, not an hour later.
- A retain is not final, so `KNOWLEDGE_SYNC_ALLOW_SUPERSEDE` does not gate it.
- Null is never sent. `keep_superseded` is in the body and the record hash only when true.

**Asking about the past.** `POST /search` takes optional `as_of` (a UTC date) and `include_superseded`. Only the worker's `past` field reaches them (it sets `include_superseded`); no caller sends `as_of` yet. Synapse sends each to a provider only when its capabilities declare it, and never both at once. A date goes as `as_of` to a provider that takes it, else as `include_superseded` plus a host filter: an edition is kept when `effective_date <= date < valid_until`. An old edition with no `valid_until` is never in force on a date. A provider with no history gets no past flag: a date is answered from what it holds, and a question with no date is Unavailable (`past_unsupported`), so it never says "it used to say" with today's text. A date is also held to the host table: an edition, or a document that never changed, that began after it never answers for it. When the host table holds an edition for the period that the provider did not return, the ask is a retry (`past_edition_missing`, 503), never "no record"; `no_edition_in_range` (404) is raised only when the host table has none, and its note names the earliest edition on the host table. The cache key holds both fields.

**The period.** `past_range` (`synapse/knowledge/pastrange.py`) reads the period from the caller's own words on UTC dates: "in 2025", "last year", "the year before 2026", "year before last", "before 2025", or no period ("the old runbook", "it used to say"). A year needs a cue word ("in", "during", "from"...) in a question framed in the past ("what was", "did", "changed"), and a number next to an amount word is no year. The caller's own dates ("born in", "opened my account in", "customer since") are never a period; "since 2024" with a change word is open-ended. While the mask is strict for the call (a date of birth, a PIN) only `{}` is sent, never the dates. The worker reads it, because the service sees only the masked query, where a year is withheld, and sends it as `past` (`start` and `end` as dates, or `{}` for no period). Such a question is asked with `include_superseded`, never `as_of`. The host holds the editions of a lineage (linked in the reply or in the host table) to the asked period, newest first when none is named. A document that never changed has no edition to choose between and is kept.

**The host's table.** `EditionTable` reads front matter and withdrawal sidecars from the approved, bank and withdrawn folders. Past answers take the host's dates, and a provider that differs is logged as drift (`drift on edition dates`, ids only). A replaced id never reaches a default ask, even when the provider says it is current. A folder that cannot be read fails the ask closed. `ApprovedTexts` returns the approved text of a replaced edition, so the evidence check passes it.

**The route.** For a past ask the first provider that keeps history is asked first. A provider that keeps none answers only with an old edition it leaked, never with today's text as if it were the past. If no provider answers, `/search` is a 503 `past edition could not be retrieved`, never a none. A period before the first edition on file is a 404 `no edition in that period` with a note of where the record starts: the worker says it plainly (`PAST_NONE`), and it is no outage. An old edition's text starts with `[Old edition, in force from <date> until <date>. Say this period when you use it.]`.

**Labels.** A new edition whose labels are not a subset of a replaced edition's is not retained (the provider would answer 422 for good). Nothing is deleted: no retain PUT is sent, the old edition stays exactly as the provider holds it, and its status is a conflict (`retain_labels_narrowed`) for a person to decide.

A default ask never gets an old edition: the provider's `superseded_by`, or the host's own superseded set, fails it. A 503 whose body is `overloaded` is deferred, not failed. The provider is parked until its `Retry-After` (whole seconds, at most 300), and its breaker is not touched. On a route with a fallback the router falls through at once. On a route with no fallback, a caller whose deadline still has 1.5 s left after a park of at most 5 s waits it out and asks once more, at most 2 callers per park. Any other caller fails at once. A 429 `busy` is handled the same way. Each wait logs `busy_wait reason=<code> wait_ms=<ms> outcome=<ok, the retry's code, or cancelled>` and counts `synapse.knowledge.provider.busy_waits`. The wait is the answer's `wait_ms`, kept out of `provider_ms`.

### How each provider type holds superseded editions

| Provider type | Example | What a retained edition is |
|---|---|---|
| Curated, judged | citetrail | A stored document with its supersession fields. The provider judges relevance and keeps a generation manifest, so an old edition appears only on a past ask. |
| Vector memory, unjudged | citemind | The old edition's spans stay in the vector store with `superseded_by` and `valid_until`. A score gate decides found or none, so a past reply is checked by the host. |
| Hybrid search with rerank, unjudged | citesearch | The old edition stays indexed and is hidden or shown by its state before ranking. A score gate decides, so the host checks dates and text. |

For every type the host still does the same checks: the evidence is part of an approved document, the date range holds, and a superseded id is never served to a default ask.

## Not in the first cut

- No `as_of` on `/search`: a provider serves current editions only.
- The provider's draft answer is ignored.
- `gate_score` on this path is synthetic (1.0, or the gate when the provider says low confidence). Do not read it as a similarity score. Nothing marks it in the console yet.


## Purge

A purge destroys a withdrawn document. It is its own action with its own token (`purge_secret_file` in the provider entry, a third file that must differ from the read and write tokens). The wire is in [the rev 8 proposal](ground-contract-rev8-purge-proposal.md).

- **Who:** an admin in the console. The dry run shows per-provider counts and the days until every store is erased. The real call needs the typed name and a hold (a plain button under reduced motion). The signed-in admin is the one approval. It travels in the request.
- **Host copy:** the withdrawn file is hollowed (front matter kept, text replaced). The id stays withdrawn and its name stays taken. A new upload of the same text needs a new id.
- **Answers:** for reason `erasure` the spoken text and the review notes of answers that used the document are replaced. Every note on a matching answer goes, not only a line about this document. The dry run and the confirm step say so only for that reason. A record names the document by its id, so a purged citation is found by id. A record logged before the id was kept names it by title: the host reads the title from the file before it is hollowed and matches on the id or that title, in the dry run count too. An erasure also replaces the stored title. The scrub ends by truncating the answers' WAL. A reader still open leaves the WAL not cut: the pass fails, the host row stays `pending` and the next pass repeats it.
- **Providers:** the outbox is not used. `sync/purge_ledger.py` (`purge.db`) keeps one row per request and provider. An event table beside it is never pruned.
- **Retries:** the engine retries with the same request id and waits at least the provider's Retry-After (with jitter). A GET that shows every store hidden is `verified`. Every store erased is `complete`. While only `backups` is hidden (a 202 until `backups_expire_on`), the engine reads the provider at most once an hour. One pass runs at a time.
- **What the providers send:** a `purged_at` in any RFC 3339 UTC form (`Z` or `+00:00`, upper or lower case, with or without a fraction), stored as `...Z` with at most microseconds. Hour 24, a leap second or any other offset is a reply that broke the contract: the row stays `pending`, an error is logged once per row (`bad_reply`) and the provider is asked again. A dry run without `artifacts` or `caches` reads as empty. A withdrawn record with no hash (citesearch, older citemind) is purged with 64 zeros. The ledger records `sha_unchecked` once, as the hash read is stored before the first send. A kept edition with no hash is refused (`no_record_hash`), since the provider checks it. An erasure drops the record hash from the ledger once the provider has stopped serving (`sha_cleared`).
- **Already purged:** a 409 `purged` or `purge_conflict` means the provider holds a purge for the id under another request. The engine reads the 410 receipt and adopts it. A provider that cannot be read at the request gets its row anyway, read at the first pass.
- **Retained editions:** a superseded edition kept as history (`indexed` with `superseded_by`) can be purged, as it is a replaced document. Its sync row may be a conflict (`retained_orphaned`, `retained_unrouted`): only the provider's record decides. The host refuses a replaced edition as `supersede_pending` while the provider serves it as current with no link. A sync conflict on the edition is refused as `sync_conflict`: a person resolves it first. A purge of the id at a provider that already purged it needs no new call.
- **Restore:** a purged id that answers live again is an alert and a new purge. The record is read again first, so the hash sent is the one the provider shows now. A 404 for a purged id is an error log and a new purge with 64 zeros.
- **One request per document:** a second request id for a purged document is refused (`already_purged`). The same request id with another reason, approver or audit id is refused (`request_id_used`).
- **Crash safety:** the host row stays `pending` until (for an erasure) the answers are scrubbed and the file is hollowed, in that order, so the title is still there for the scrub. A purged replaced edition is withdrawn for the router at once: the sync snapshot is read again after the host copies. An erasure row also checks the ledger's own WAL at every read-back, and a busy log fails the pass until it is cut. Every pass and every start finishes it, with or without a provider to send to.
- **Progress:** the detail page reads the status again every 30 seconds while a provider is pending or only verified. A provider past `purge_complete_days` shows an Overdue pill. The date on the page is when the purge was requested (`requested_at`), not when a provider finished.
- **No `supports.purge`:** no call is sent. The console lists the provider as a manual step. A provider whose capabilities are not loaded yet is neither: the request is refused (`provider_unreachable`) and the pass skips it.
- **Overdue:** an alarm is logged once per row (it survives a restart) when a purge is not complete after the provider's own `purge_complete_days` plus one hour. `purge_complete_days` is the provider's `backup_retention_days`. The status carries `overdue` per provider. Any legal deadline is the owner's to set and is not coded here.
- **Tokens:** the purge token must differ from every other token: the read, write and purge tokens of all providers and the host's own read and write bearers. `purge.db` is mode 600.
- **Policy note, one bearer:** the console reaches the purge routes of the knowledge service with the same write bearer as withdraw. mTLS limits the routes to the `console` identity, and the console allows `document.purge` to admins only. A separate purge bearer needs a new secret in the console and in the deployment, and is not built. A leaked console-to-knowledge bearer can therefore withdraw and purge until one is added.
- **Audit:** the console writes an attempt row and a result row. The result reason is `purged_<reason>`. The `audit_id` it sends is the `purge_request_id`, because audit rows carry no id. A replay (the same request id again) writes no second result row.
- **Not done here:** Langfuse traces are not scrubbed (shared with oncall). Bank files live in git, so a purge cannot remove their history.