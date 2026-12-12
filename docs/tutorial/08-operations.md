# 10. Operations

This section covers day-two work: rebuild one service, roll back, renew certificates, set the agent identity check and keep images tidy.

## Rebuild and recreate one service

Tag the current image first so you can roll back. Then build and recreate only the service you changed.

```sh
podman tag synapse-app:latest synapse-app:pre-<sha>
scripts/build_images.sh app
podman compose --env-file .env -f deploy/compose.yaml -f deploy/compose.mtls.yaml \
  -f deploy/compose.demo.yaml -f deploy/compose.demo-mtls.yaml \
  up -d --no-deps --force-recreate agent
```

- `agent` runs two replicas. Compose recreates both at once, so for about 10 seconds no worker takes calls.
- `scripts/stack.sh up` on a partly running stack starts only missing services and removes nothing.

## Roll back

- Image: `podman tag synapse-app:pre-<sha> synapse-app:latest`, then recreate the service as above.
- Flow: `python -m synapse.flow rollback FLOW --reason TEXT`, or bind the older version with `bind LINE FLOW@VERSION`.

## Certificates

Leaf certificates last 24 hours by default. This stack sets `SYNAPSE_PKI_LEAF_HOURS=336` (14 days). Renew before they expire: `scripts/pki.py status` prints the dates.

```sh
scripts/synapse init --leaf-hours 336
STACK_DEMO=1 STACK_MTLS=1 scripts/synapse rotate leaf --yes
.venv/bin/python scripts/pki.py status
```

- Renewal keeps the CA and issues new leaves. The renewer started by `stack.sh up` restarts Langfuse's TLS proxy after a renewal.
- Before you roll the CA, tell every project that trusts the public `ca.crt`. Then run `scripts/synapse trust-ca`.
- An expired client certificate fails closed: the call is refused.

## Agent identities

Call-state refuses a worker request that names an agent other than the call's active one (`SYNAPSE_AGENT_IDENTITY_CHECK=strict`, the default). Set `log` on `callstate` to record mismatches without refusing. Old `live/agent-<name>-client` folders are no longer renewed; `scripts/pki.py status` marks them retired and they can be deleted. See [section 9](09-security-and-tracing.md).

## Reset and image hygiene

- `stack.sh down` and `reset` need `STACK_CONFIRM_DESTROY=1`. Both keep the Langfuse volumes.
- Each image build reads its own `.containerignore` (`./.containerignore`, `deploy/tts/`, `deploy/livekit.Dockerfile.containerignore`) so models and `node_modules` stay out.
- The tts image gets its two Kokoro files from a separate `kokoro` build context. `build_images.sh` copies them out of `models/` (a symlink is fine) and checks their SHA-256 against `deploy/manifest.toml` before any podman step. A missing or changed file stops the build: run `scripts/fetch_models.py`.
- Remove old images by tag (`podman rmi synapse-app:pre-<sha>`). Never `prune`.
