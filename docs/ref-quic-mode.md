# QUIC mode (MoQ over WebTransport)

The default stack runs stock upstream LiveKit and the stock `livekit-client` SDK. Every call uses plain WebRTC over UDP. QUIC mode is an opt-in: the browser sends and receives media with MoQ on WebTransport, the agent workers stay on WebRTC, and LiveKit bridges the two.

QUIC mode needs three forks, a Go build of LiveKit and a pinned certificate. The default setup needs none of them. The forks are private, so QUIC mode is not available to readers of this repository yet.

## What you need

| Need | Why |
|---|---|
| `STACK_MTLS=1` | The QUIC overlay builds on the mTLS LiveKit config |
| `STACK_QUIC=1` | Turns the mode on. Strict `0`/`1`, remembered in `results/stack/choice.STACK_QUIC` (`scripts/scratch_reset` clears it) |
| `git`, `pnpm` | `scripts/fetch_forks.sh` clones the forks and builds the SDK |
| The three forks | Pinned by commit in `deploy/manifest.toml` (`[[build]]` entries) |
| The fork LiveKit image | `localhost/synapse-livekit:latest`, built by `scripts/build_images.sh` |
| The WebTransport certificate | Written by `scripts/wt_cert.py` on the first QUIC `up` |
| Chrome | The only browser tested |

## Set it up

1. Fetch the forks and build the SDK:

   ```sh
   scripts/fetch_forks.sh
   ```

2. Build the images, including the fork LiveKit image:

   ```sh
   STACK_QUIC=1 scripts/build_images.sh
   ```

3. Start or recreate with QUIC on:

   ```sh
   STACK_MTLS=1 STACK_QUIC=1 scripts/stack.sh recreate livekit callstate
   ```

`STACK_QUIC=1 scripts/setup.sh` runs steps 1 and 2 as part of a fresh setup. `scripts/preflight` fails with `quic.forks` when QUIC is on and the forked SDK is missing. `stack.sh up` refuses a missing `synapse-livekit` image or SDK build.

Back to the default:

```sh
STACK_MTLS=1 STACK_QUIC=0 scripts/stack.sh recreate livekit callstate
```

`recreate` also recreates the `livekit-tls` sidecar. LiveKit signalling is down for a few seconds, so do it between calls.

## What changes

`STACK_QUIC=1` layers `deploy/compose.quic.yaml` last.

| Piece | Default | QUIC mode |
|---|---|---|
| livekit image | `docker.io/livekit/livekit-server` v1.14.0, pinned by digest | `localhost/synapse-livekit:latest` (fork build) |
| livekit config | `livekit.yaml` or `livekit.mtls.yaml` | `livekit.quic.yaml`: the mTLS config plus a `webtransport` listener on UDP 9990, published on `127.0.0.1:9990/udp` |
| callstate | `CALLER_TRANSPORT=webrtc` | `CALLER_TRANSPORT=moq`, `LIVEKIT_WT_PORT=9990`, `LIVEKIT_WT_CERT_HASH`, `LIVEKIT_WS_URL=wss://127.0.0.1:9980` |
| console, customer | CSP `connect-src` allows `wss://call.localhost:9980` | Allows `wss://127.0.0.1:9980`. `stack.sh` exports it once as `CALLER_LIVEKIT_WS_URL` |
| `/sdk` on callstate | Stock `livekit-client`, baked into the app image | The fork build (`vendor/client-sdk-js/dist`, or `SDK_DIST`), mounted over it |

## How the call page picks the SDK

The call page (`synapse/web/index.html`) has one code path. It imports `/sdk/livekit-client.esm.mjs`, and the mode decides what is there:

- Default: the app image copies `node_modules/livekit-client/dist` (the version pinned in `synapse/console/web/package-lock.json`) to `/sdk`.
- QUIC mode: `compose.quic.yaml` mounts the fork's `dist` at `/sdk`, over the stock copy.

The builds differ: stock `livekit-client` 2.26.3 (145 exports), the fork 2.23.0 (139). Both export everything the page imports: `Room`, `RoomEvent`, `ParticipantKind` and `Track`. The page passes the `quic` connect option only when call-state answers `transport: moq`. Only the fork reads that option. In MoQ mode the page blocks WebRTC, so a stock SDK, a failed QUIC session (the fork then retries over WebRTC) or a browser without WebTransport all end with `QUIC mode is on, but no QUIC session started`, plus the underlying error.

The SDK fork is built from its pinned checkout. `@iamashraf/quic-rtc-client` was not found on registry.npmjs.org on 2026-12-13, so nothing installs it from npm.

## The three forks

| Checkout under `$G` (default `vendor/`, git-ignored) | Remote and branch |
|---|---|
| `livekit-quic` | `iamashraf/livekit-quic`, `quic-moq` |
| `moqtransport-quic` | `iamashraf/moqtransport-quic`, `hang-interop` |
| `client-sdk-js` | `iamashraf/client-sdk-js`, `quic-moq` (always `vendor/client-sdk-js`) |

`scripts/fetch_forks.sh` clones each one shallow at its pin and builds the SDK `dist` (`pnpm install --frozen-lockfile && pnpm build`) when missing. It refuses a checkout with local changes or another origin.

`scripts/build_images.sh` applies `deploy/livekit-quic.patch` to a temporary copy of `livekit-quic` and tags the result `synapse-livekit:latest`. The patch adds `webtransport.bind_addresses`, so QUIC binds all interfaces while signalling stays on loopback. `LIVEKIT_SRC` points the build at another checkout.

## Certificate

Chrome refuses a locally added CA for QUIC (`QUIC_TLS_CERTIFICATE_UNKNOWN`). So the listener uses its own certificate, and the page pins it with `serverCertificateHashes`.

- `scripts/wt_cert.py` writes `.pki/webtransport/tls.{crt,key}`: self-signed ECDSA P-256, valid 13 days (Chrome's limit is 14).
- `stack.sh` reads the hash on every compose call and exports it to callstate.
- A due pair (under 3 days left) is replaced only by `scripts/stack.sh recreate livekit callstate`. Nothing runs that on a timer, so run it at least every 10 days.
- `stack.sh status` prints the expiry. `synapse doctor` has the `pki.webtransport` check, which skips when QUIC is off.

## Verify

Open `https://127.0.0.1:8800/` in Chrome and start a call. Then check:

- `window.__synapse.transport === 'moq'` and `window.__synapse.quic === true`.
- The agent answers and its reply plays.
- `podman logs synapse-livekit-1` shows `participant uses quic media` for `caller-<call id>`.

## Known limits

- mTLS only.
- `call.localhost` does not work: Chrome tries `::1` first for QUIC, and the port is published on IPv4 only.
- Tested with Chrome only.
- The fork LiveKit is upstream `master` from after v1.13.11 plus the QUIC work. The default stock image is the v1.14.0 release, so the two servers differ beyond QUIC.
