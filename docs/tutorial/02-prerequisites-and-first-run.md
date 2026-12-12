# 2. Prerequisites and first run

This section takes a fresh clone to a running stack. The stack is containers on podman plus a native Whisper process on the Mac.

## Prerequisites

- macOS on Apple silicon, with `uv`, `podman`, `node` and `npm` installed. `scripts/setup.sh` stops if one is missing.
- The exact `uv` version in `pyproject.toml` (`required-version`). The script names it if yours differs.
- A Claude login for the `ant` profile. Speech needs no cloud account.
- The Podman VM must accept the `cgr.dev/chainguard` image scope. `setup.sh` prints the policy entry to add if it does not.

## Shared machine rule

If other projects use the same podman machine, only add. Never run `down`, `stop`, `rm` or `prune` on containers or volumes you did not create. `podman volume prune` removes the traces of every stopped stack, Langfuse included.

## First run

1. Set up the environments, models and images. This runs once and is safe to repeat.

```sh
scripts/setup.sh
```

2. Create every secret and certificate up front (see [Setup and secrets](../setup.md)).

```sh
scripts/synapse init
```

3. Start the stack with the demo and mutual TLS layers.

```sh
STACK_DEMO=1 STACK_MTLS=1 scripts/stack.sh up
```

4. Check every container.

```sh
STACK_DEMO=1 STACK_MTLS=1 scripts/stack.sh status
```

`status` lists each service as `running healthy` and exits non-zero if any is not. Whisper appears as `whisper` on `127.0.0.1:8711`.

## What `up` does for you

- Creates `.env` (mode 600) with the generated ids, and one mode-600 file per credential under `.secrets/`, including `.secrets/langfuse/admin_password`. Read secrets from those files. Do not paste them anywhere.
- With `STACK_MTLS=1`: creates a local certificate authority under `.pki/` and starts a certificate renewer.
- Rebuilds the `synapse-app` image only when its source changed.

Next, trust the certificate authority: [3. Trust the CA and find the URLs](03-trust-the-ca-and-urls.md).
