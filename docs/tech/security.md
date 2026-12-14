# Security: identities, egress and where secrets live

Mode: explanation. Services talk over mutual TLS (mTLS) with short-lived certificates from a local certificate authority (CA). Each certificate names one identity, and each service lets only listed identities reach each route. Traffic that leaves the machine goes through an allow-list proxy. This page explains those three parts and points to the guard and policy code that sits above them.

For commands see [2-certs-and-secrets.md](../2-certs-and-secrets.md) and [ops/ca-recovery.md](../ops/ca-recovery.md). For code-pattern checks see [4-security-checks.md](../4-security-checks.md).

## Local CA and identities

The CA is a self-made root with a name constraint. It can sign only the DNS names and IP addresses the identity list needs, so a leaked CA key cannot vouch for a public site (`synapse/pki/local_ca.py:41`, `:49`, `:57`). It uses P-256 keys and has a path length of 0 (`local_ca.py:50`, `:55`). The CA lives 90 days, and a next CA is prepared 30 days before it ends (`synapse/pki/spec.py:9`, `:10`).

`IDENTITIES` lists every identity: its DNS names, whether it may hold a server certificate, a client certificate or both (`spec.py:42`). The worker has one client identity, `agent`, for every AI agent (`spec.py:40`). Each leaf carries a SPIFFE-style URI `spiffe://synapse.internal/<name>` (`spec.py:76`, `local_ca.py:170`).

A leaf lives 24 hours by default, bounded between 9 hours and 30 days by `SYNAPSE_PKI_LEAF_HOURS` (`spec.py:13`, `:20`). Renewal starts 8 hours before expiry (`spec.py:21`). Before signing, `issue` checks the identity against the CA's own name constraints and refuses what a verifier would reject (`local_ca.py:137`, `:145`).

## Who may call which route

Each service has a table from `"<METHOD> <route>"` to the set of identities allowed (`synapse/tls/policies.py:25` for call-state, `:133` memory, `:146` knowledge). `*` means any CA-issued identity, never the browser (`synapse/tls/identity.py:15`). A route with no entry is refused (`identity.py:18`).

```mermaid
sequenceDiagram
    participant C as Caller service
    participant L as Listener
    participant P as PolicyMiddleware
    participant H as Handler
    C->>L: TLS handshake with client cert
    L->>L: peer_identity from the one URI SAN
    L->>P: request, state.peer set
    P->>P: allowed(policy, METHOD route, peer)
    alt listed
        P->>H: run handler
    else not listed
        P-->>C: 403 identity not allowed
    end
```

Look for: the check runs before the body is read (`synapse/tls/asgi.py:107`, `:124`, `:131`).

`peer_identity` returns a name only when the certificate has exactly one URI SAN of the right form (`identity.py:8`). A listener with no client certificate, such as the browser listener, names its peer `browser` (`asgi.py:93`). A listener that requires a certificate closes a connection with no identity (`asgi.py:95`).

`check_policy` refuses to start a service when a route has no entry or an entry has no route (`asgi.py:139`, `:165`). A new route without a policy line therefore fails at start, not at run time.

## Certificates reload without a restart

Each listener checks its certificate folder every `TLS_RELOAD_SECONDS`, 30 by default (`asgi.py:36`, `:77`). On a change it builds a whole new context and swaps it in. A refused pair keeps the old one and logs once (`asgi.py:58`). `server_context` refuses an expired certificate (`synapse/tls/files.py:37`, `:61`) and sets a TLS 1.2 minimum (`files.py:63`). A new CA is added to the live trust store, and the old one is dropped only on restart (`asgi.py:70`).

Langfuse reads its certificates only at start. The renewer therefore runs `scripts/restart_langfuse.sh` after each renewal (`scripts/stack.sh:168`).

## Certificate and identity lifecycle

The code has no state machine for this. It has date checks and a renew loop. The flowchart below is read from `scripts/pki.py`, not model checked.

```mermaid
flowchart TD
    A[pki.py init --if-absent] -->|no CA yet| B[create CA, 90 days]
    A -->|CA exists| C
    B --> C[renew: for each identity folder]
    C --> D{leaf missing, within 8 h of expiry, wrong issuer, or ca.crt differs from bundle}
    D -->|no| E[keep]
    D -->|yes| F[issue leaf, write key then cert then ca.crt]
    F --> G[services reload within 30 s]
    E --> H[watch wakes every 60 s]
    G --> H
    H --> C
    C --> I{CA within 30 days of end and no next CA}
    I -->|yes| J[prepare next CA, in the trust bundle]
    J --> K[rotate ca: switch issuer, old CA kept in bundle until it expires]
    K --> C
```

Look for: `watch` never switches the issuer. That is a manual step (`scripts/pki.py:71`, `:81`, `:141`).

`write_identity` writes the key, then the certificate, then the CA bundle, each by temp file and rename (`synapse/pki/store.py:36`, `:21`). A reader that sees a new key with an old certificate refuses the pair (`store.py:37`). `check` fails when the CA or a leaf has under `--min-hours` left, or when a next CA exists and the CA ends within 7 days (`pki.py:102`, `:110`).

The CA switch is not one atomic step. A crash between the key and certificate writes leaves a pair that `load` refuses. See [ops/ca-recovery.md](../ops/ca-recovery.md) (`local_ca.py:111`, `:114`).

## Egress allow-list proxy

The proxy is a plain TCP server with a default deny. It reads only the request line, and only `CONNECT host:port` is accepted (`synapse/egress/proxy.py:204`, `:213`). It starts only when the allow-list, forwards or HTTP forwards are not all empty (`proxy.py:88`).

```mermaid
flowchart TD
    A[CONNECT host:port] --> B{parse_connect valid}
    B -->|no: bad host, IP literal, IDN| X[400]
    B -->|yes| C{host:port on allow-list}
    C -->|no| Y[403 not on the allow-list]
    C -->|yes| D[resolve once]
    D --> E{every address public}
    E -->|no| Z[403 address not public]
    E -->|yes| F[connect to the returned address]
    F -->|fail| W[502]
    F -->|ok| G[200, tunnel with idle and total timeouts]
```

Look for: the proxy connects to the address it resolved, so a second lookup cannot swap in a private one (`proxy.py:108`, `:117`, `:228`).

`parse_connect` refuses IP literals, numeric hosts and `xn--` names, so `127.1` and `2130706433` cannot reach it (`proxy.py:41`, `:55`). The list entries pass the same parser, so an IP cannot be listed (`proxy.py:91`). A tunnel ends after 120 seconds idle or 3600 in total (`proxy.py:21`, `:22`). The log keeps only host, port, decision and byte counts (`proxy.py:120`).

Two other modes exist. `EGRESS_FORWARD` maps a local port to one fixed target. `EGRESS_HTTP_FORWARD` does the same for HTTP, and passes only the routes in `EGRESS_HTTP_ROUTES` (`proxy.py:65`, `:261`). The local-model relay uses both, with no allow-list, so every `CONNECT` is denied (`deploy/compose.local-models.yaml:13`, `:26`). The demo connector proxy allows exactly one mock host (`deploy/compose.demo.yaml:203`).

Not covered: in the base stack, `agent`, `studio-assistant` and `control` sit on the `egress` network and reach the model providers directly. The compose file says they are "not restricted to those destinations" (`deploy/compose.yaml:86`, `:499`, `:574`). The proxy is not on that path. `synapse.providers check --stack` reports the egress hosts, and the owner edits them (`scripts/stack.sh:687`).

## Guard and policy at a glance

Two layers sit above transport. Both default to deny.

| Layer | What it decides | Where | See |
|---|---|---|---|
| Route policy | Which identity may call which route | `synapse/tls/policies.py` | above |
| Action policy | Whether an actor may do an action on a resource, with a rule id in the answer | `synapse/policy/engine.py:66` `authorize` | `synapse/policy/rules.py:27` |
| Guard floor | The loosest setting any studio profile may have | `synapse/guard/floor.py:37` `compute_sha` | [3-prompt-releases.md](../3-prompt-releases.md) |
| Screen levels | `standard` or `strict` input screen | `synapse/guard/levels.py:11` `screen_at` | [3-human-in-the-loop.md](../3-human-in-the-loop.md) |
| Untrusted text | Outside text is quoted and screened before a model reads it | `synapse/guard/__init__.py:24` `quote_untrusted` | not covered |
| Caller data placement | Recall, card rows and handoff record values reach the voice model as one quoted user data block per request, never in the system prompt | `synapse/workers/caller_data.py` | `tests/test_caller_data.py` |

`authorize` runs deny rules first, then allow rules with their conditions. No match gives rule `P29`, "default deny". An error gives `P-ERR` and a refusal, never a raise (`synapse/policy/engine.py:15`, `:66` to `:94`). The decision carries a hash of the rules and the code they run (`synapse/policy/rules.py:162`). A studio release also pins the guard floor hash, so a bundle built on another floor is stale (`synapse/studio/bundle.py:497`, see [release-signing.md](release-signing.md)).

## Secret locations

Names and places only, no values. All secret files are created owner-only and never overwritten (`scripts/stack.sh:394`, `:422`; `synapse/setup/init.py:1`).

| Place | Holds |
|---|---|
| `.env` (mode 600) | LiveKit key id, Langfuse public key and MinIO user |
| `.secrets/<service>/` | One file per secret: LiveKit, Langfuse, call-state Postgres, memory, knowledge, studio |
| `.secrets/audit/<service>/` | Audit HMAC keys `kNNNN.key`, add-only |
| `.secrets/studio/bundle-keys/` | The bundle signing ring (see [release-signing.md](release-signing.md)) |
| `.secrets/seed/`, `.secrets/demo/` | Seed credentials, the date-of-birth pepper, voiceprint store |
| `results/stack/staff_token` | The staff token for call-state, console, memory and observer |
| `.pki/ca`, `.pki/live/<identity>-<role>/` | CA key and certificate, then each leaf as `tls.key`, `tls.crt`, `ca.crt` |

The classes, their consumers and whether each can rotate are in `synapse/setup/registry.py:41` (`roll-safe`, `data-tied`, `add-only`, `external`). Data-tied values, such as the Langfuse salt, refuse to rotate because new values would make stored data unreadable (`registry.py:25`, `:60`).

## Not covered

- Console user login, roles and step-up. Only the transport layers were read.
- The browser-facing listener's cookie and CSP settings.
- How each service picks its `Listener` list. `serve_async` takes it as an argument (`asgi.py:165`).

## Entry points

| Symbol | File:line | What it does |
|---|---|---|
| `LocalCA.issue` | `synapse/pki/local_ca.py:137` | Sign one identity's leaf |
| `LocalCA.switch_issuer` | `synapse/pki/local_ca.py:111` | Make the next CA the issuer |
| `IDENTITIES` | `synapse/pki/spec.py:42` | Who may hold a certificate |
| `peer_identity` | `synapse/tls/identity.py:8` | Name from the URI SAN |
| `allowed` | `synapse/tls/identity.py:15` | Deny by default route check |
| `PolicyMiddleware` | `synapse/tls/asgi.py:107` | 403 before the body is read |
| `require_tls` | `synapse/tls/switch.py:8` | One switch for plain http or TLS |
| `renew`, `watch` | `scripts/pki.py:71`, `:139` | Renew leaves, loop |
| `parse_connect` | `synapse/egress/proxy.py:41` | Validate a tunnel request |
| `resolve_public` | `synapse/egress/proxy.py:108` | Refuse non-public addresses |
| `authorize` | `synapse/policy/engine.py:66` | Action decision with rule id |
