# QUIC caller (MoQ over WebTransport)

The call page joins a call over QUIC by default. The browser sends and receives media with MoQ on WebTransport. The agent workers stay on stock WebRTC, and LiveKit bridges the two. WebRTC is the fallback: `STACK_QUIC=0`.

## What changes

`STACK_QUIC=1` layers `deploy/compose.quic.yaml` last. It is the default whenever `STACK_MTLS=1`, because QUIC needs mTLS. Without `STACK_MTLS=1` the stack stays on WebRTC.

| Piece | Change |
|---|---|
| livekit | Config `deploy/livekit.quic.yaml` (the mTLS config plus a `webtransport` listener on UDP 9990), publish `127.0.0.1:9990/udp` |
| callstate | `CALLER_TRANSPORT=moq`, `LIVEKIT_WT_PORT=9990`, `LIVEKIT_WT_CERT_HASH`, `LIVEKIT_WS_URL=wss://127.0.0.1:9980` |
| console, customer | `LIVEKIT_WS_URL` (their CSP `connect-src`) is the same value as call-state's. `stack.sh` exports it once as `CALLER_LIVEKIT_WS_URL`; the pinned WebTransport certificate covers `127.0.0.1`, `call.localhost` and `localhost` |
| call page | Unchanged. In MoQ mode it blocks `RTCPeerConnection` so a failed MoQ session fails visibly |
| SDK | `SDK_DIST` defaults to the forked SDK build (`vendor/client-sdk-js/dist`, in the repo) |

## The three forks

QUIC needs three forks, pinned by commit in `deploy/manifest.toml` (`[[build]]` entries with a `commit`).

| Checkout under `$G` (default `~/github_space`) | Remote and branch |
|---|---|
| `livekit-quic` | `iamashraf/livekit-quic`, `quic-moq` |
| `moqtransport-quic` | `iamashraf/moqtransport-quic`, `hang-interop` |
| `client-sdk-js` | `iamashraf/client-sdk-js`, `quic-moq` (cloned to `vendor/client-sdk-js` in the repo, not `$G`) |

`scripts/fetch_forks.sh` clones each one shallow at its pin, moves an existing one to the pin, and builds the SDK `dist` (`pnpm install --frozen-lockfile && pnpm build`) when it is missing. It refuses a checkout with local changes or another origin. `scripts/setup.sh` runs it before the image build. It needs `git` and `pnpm`.

`scripts/build_images.sh` applies `deploy/livekit-quic.patch` to a temporary copy of `livekit-quic` and tags the result `synapse-livekit:latest`. The patch adds `webtransport.bind_addresses`: under mTLS signalling binds `127.0.0.1`, which a published container port cannot reach, so QUIC binds all interfaces and signalling stays on loopback. `LIVEKIT_SRC` points the build at another checkout.

## Certificate

Chrome refuses a locally added CA for QUIC (`QUIC_TLS_CERTIFICATE_UNKNOWN`), even when it trusts that CA over TCP. So the listener uses its own certificate and the page pins it with `serverCertificateHashes`.

- `scripts/wt_cert.py` writes `.pki/webtransport/tls.{crt,key}`: self-signed ECDSA P-256, valid 13 days (Chrome's limit is 14).
- `stack.sh` reads the hash on every compose call and exports it to callstate. It writes a pair only when none exists.
- LiveKit reads the certificate only at start, and callstate pins the hash when it is created. So a due pair (under 3 days left) is replaced only when one command force-recreates both: `scripts/stack.sh recreate livekit callstate`. A plain `up` names no services, so it never renews.
- Nothing runs that on a timer. Run it at least every 10 days.
- `stack.sh status` and `up` print the expiry and warn inside the 3-day window. `synapse doctor` has the `pki.webtransport` check: it fails when the certificate is missing or expired, warns within 3 days, and skips when QUIC is off.

## Switch on

```sh
STACK_MTLS=1 scripts/stack.sh recreate livekit callstate
```

Use the stack's other flags as usual. QUIC is on by default under `STACK_MTLS=1`, so there is nothing else to set. `recreate` removes the stateless `livekit-tls` sidecar by name, creates `livekit` and `livekit-tls` again, parent first, and renews a due certificate. LiveKit signalling is down for a few seconds in between, so no call can start then. Do it between calls.

## Switch back to WebRTC

```sh
STACK_QUIC=0 STACK_MTLS=1 scripts/stack.sh recreate livekit callstate
```

`STACK_QUIC` is strict: unset, `0` or `1`. A value you set is remembered in `results/stack/choice.STACK_QUIC`, so later `stack.sh` calls from a bare shell keep it. `STACK_QUIC=1` without `STACK_MTLS=1` is refused.

## Verify

Open `https://127.0.0.1:8800/` in Chrome and start a call. Then check:

- `window.__synapse.transport === 'moq'` and `window.__synapse.quic === true`.
- The agent answers and its reply plays.
- `podman logs synapse-livekit-1` shows `participant uses quic media` for `caller-<call id>`. The agent joins over WebRTC.
- The call ends normally in the console and its trace is in Langfuse.

## Known limits

- mTLS only. The plain stack has a different LiveKit config, and this overlay has no copy of it.
- `call.localhost` does not work for QUIC. Chrome tries `::1` first and does not fall back, and the port is published on IPv4 only.
- Tested with Chrome only.
