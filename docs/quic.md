# QUIC caller (MoQ over WebTransport)

The call page can join a call over QUIC instead of WebRTC. The browser sends and receives media with MoQ on WebTransport. The agent workers stay on stock WebRTC, and LiveKit bridges the two. It is an opt-in overlay; the default stack stays on WebRTC.

## What changes

`STACK_QUIC=1` layers `deploy/compose.quic.yaml` last. It needs `STACK_MTLS=1`.

| Piece | Change |
|---|---|
| livekit | Image `localhost/synapse-livekit:quic`, config `deploy/livekit.quic.yaml` (the mTLS config plus a `webtransport` listener on UDP 9990), publish `127.0.0.1:9990/udp` |
| callstate | `CALLER_TRANSPORT=moq`, `LIVEKIT_WT_PORT=9990`, `LIVEKIT_WT_CERT_HASH`, `LIVEKIT_WS_URL=wss://127.0.0.1:9980` |
| call page | Unchanged. In MoQ mode it blocks `RTCPeerConnection` so a failed MoQ session fails visibly |
| SDK | `SDK_DIST` already defaults to the forked SDK (`$G/client-sdk-js/dist`, branch `quic-moq`) |

## The LiveKit image

The fork binds the WebTransport listener to `bind_addresses`. Under mTLS that is `127.0.0.1`, which a published container port cannot reach. A small fork patch (`deploy/livekit-quic.patch`) adds `webtransport.bind_addresses`, so QUIC listens on all interfaces while signalling stays on loopback.

Build it under its own tag, so `latest` is untouched:

```sh
git -C $G/livekit-moq-synapse worktree add --detach /tmp/lk-wt 7026763b
git -C /tmp/lk-wt apply "$PWD/deploy/livekit-quic.patch"
podman build --ignorefile deploy/livekit.Dockerfile.containerignore -t synapse-livekit:quic \
  -f deploy/livekit.Dockerfile --build-context moqtransport=$G/moqtransport /tmp/lk-wt
```

## Certificate

Chrome refuses a locally added CA for QUIC (`QUIC_TLS_CERTIFICATE_UNKNOWN`), even when it trusts that CA over TCP. So the listener uses its own certificate and the page pins it with `serverCertificateHashes`.

- `scripts/wt_cert.py` writes `.pki/webtransport/tls.{crt,key}`: self-signed ECDSA P-256, valid 13 days (Chrome's limit is 14).
- `stack.sh` runs it on every compose call. It issues a new pair when fewer than 3 days are left and exports the hash to callstate.
- LiveKit reads the certificate only at start. Renew by recreating livekit and callstate (below) at least every 10 days.

## Switch on

```sh
STACK_DEMO=1 STACK_MTLS=1 STACK_CONSOLE_TLS=1 STACK_QUIC=1 scripts/stack.sh recreate livekit livekit-tls callstate
```

`recreate` refuses `livekit` while `livekit-tls` exists, because the sidecar shares its network namespace. Removing `synapse-livekit-tls-1` first is the order `docs/runbooks/secrets-rollout.md` gates on an owner window.

## Switch back

`STACK_QUIC` is remembered in `results/stack/choice.STACK_QUIC`. Set it to 0 and recreate the same services:

```sh
STACK_DEMO=1 STACK_MTLS=1 STACK_CONSOLE_TLS=1 STACK_QUIC=0 scripts/stack.sh recreate livekit livekit-tls callstate
```

## Verify

Open `https://127.0.0.1:8800/` in Chrome and start a call. Then check:

- `window.__synapse.transport === 'moq'` and `window.__synapse.quic === true`.
- The agent answers and its reply plays.
- `podman logs synapse-livekit-1` shows `participant uses quic media` for `caller-<call id>`. The agent joins over WebRTC.
- The call ends normally in the console and its trace is in Langfuse.

## Known limits

- mTLS only. The plain stack has a different LiveKit config, and this overlay has no copy of it.
- The certificate needs a recreate within 10 days. Nothing restarts LiveKit for it.
- `call.localhost` does not work for QUIC. Chrome tries `::1` first and does not fall back, and the port is published on IPv4 only.
- Tested with Chrome only.
