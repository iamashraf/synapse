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
- `stack.sh` reads the hash on every compose call and exports it to callstate. It writes a pair only when none exists.
- LiveKit reads the certificate only at start, and callstate pins the hash when it is created. So a due pair (under 3 days left) is replaced only by a force-recreate of both, with `--renew`.
- Renew at least every 10 days with the switch-on sequence below.

## Switch on

`STACK_QUIC=1` only picks the files. `stack.sh recreate livekit` always refuses under mTLS, because `livekit-tls` shares livekit's network namespace (`docs/runbooks/secrets-rollout.md`). Until recreate handles `livekit-tls` the way it handles `console-tls`, switching needs an owner window and this one-off sequence. Flags as on the live stack:

```sh
cd deploy
H="$(../.venv/bin/python ../scripts/wt_cert.py ../.pki/webtransport --renew)"
podman rm -f synapse-livekit-tls-1  # the sidecar: stateless, created again below
G=$HOME/github_space SECRETS_DIR="$PWD/../.secrets" COMPOSE_PROFILES= LIVEKIT_WT_CERT_HASH="$H" podman compose --env-file ../.env \
  -f compose.yaml -f compose.studio-ant-login.yaml -f compose.mtls.yaml -f compose.mcp-apps.yaml -f compose.console-tls.yaml \
  -f compose.demo.yaml -f compose.demo-mtls.yaml -f compose.quic.yaml -f compose.callstate-pg.yaml --profile callstate-pg \
  up -d --no-deps --force-recreate livekit livekit-tls callstate
```

Then `echo 1 > ../results/stack/choice.STACK_QUIC`, so later `stack.sh` calls keep the overlay.

## Switch back

The same sequence without `-f compose.quic.yaml` and without `LIVEKIT_WT_CERT_HASH`. Then `echo 0 > ../results/stack/choice.STACK_QUIC`.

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
