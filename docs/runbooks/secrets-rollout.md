# Secrets rollout: from env values to files

This runbook moves the live stack's credentials from environment values to files under `/run/secrets` (decision 0110). Each step recreates one service with the same values. Nothing rotates and no volume changes.

## Rules for every step

- Recreate only the named service. Never `down`, `rm`, `prune` or `reset`, and never touch a `synapse_langfuse_*` volume.
- Use the overlays the stack runs with. Today that is `O="STACK_DEMO=1 STACK_MTLS=1 STUDIO_USE_ANT_LOGIN=1"`.
- Recreate with `env $O scripts/stack.sh recreate <service>`. It runs `compose up -d --no-deps --force-recreate` on that service only.
- Verify each step three ways: the service is healthy (`scripts/stack.sh status`), its feature works, and `scripts/check_inspect_clean.sh` prints `PASS <container>`. The script prints names and PASS/FAIL only.
- No `scripts/stack.sh up` (or `down`) until step 12 is done: `up` recreates services on the new wiring all at once. The certificate renewer only runs `podman restart`, which keeps each container's old wiring.
- Steps 6 to 11 recreate shared Langfuse services and pause sibling project's traces. Get the owner's GO and warn sibling project first.

## Rollback for any step

The old compose still works until step 12, because `.env` keeps its lines. To roll back one service:

```sh
git restore --source b9fd78c7 --worktree -- deploy/compose.yaml deploy/compose.mtls.yaml   # the pre-0110 files, nothing staged
env $O scripts/stack.sh recreate <service>
git restore --source HEAD --worktree -- deploy/compose.yaml deploy/compose.mtls.yaml       # back to 0110; that service stays on the old wiring
```

The new image reads a plain value with a warning, so an app service rolled back this way starts. The image's source id does not cover the compose files, so `recreate` does not call the image stale. Do not roll back past step 12.

## Steps

| # | What | Command | Feature check |
|---|---|---|---|
| 1 | Copy each `.env` value into its file (no container changes) | `scripts/stack.sh ensure-secrets`, then `scripts/stack.sh secrets-check` | no MISSING, no DIFFERS (exit 0); `livekit/keys` has no `.env` line |
| 2 | New image; console and knowledge get the start-up check | `scripts/build_images.sh app`, then `env $O scripts/stack.sh recreate console knowledge` | console login, an answers page |
| 3 | callstate: livekit secret, tracing key, test token | `env $O scripts/stack.sh recreate callstate` | a call starts; a trace lands in Langfuse |
| 4 | memory: tracing key | `env $O scripts/stack.sh recreate memory` | a recall in a call; a memory span in Langfuse |
| 5 | agent (both replicas) | `env $O scripts/stack.sh recreate agent` | an e2e call connects and speaks |
| 6 | livekit `--key-file` (livekit-tls follows) | `env $O scripts/stack.sh recreate livekit` | an e2e call connects |
| 7 | langfuse-redis: config file, not argv | `env $O scripts/stack.sh recreate langfuse-redis` | healthy; web and worker still healthy |
| 8 | langfuse-clickhouse `CLICKHOUSE_PASSWORD_FILE` | `env $O scripts/stack.sh recreate langfuse-clickhouse` | healthy (the probe runs an authenticated query) |
| 9 | langfuse-minio: password from its file | `env $O scripts/stack.sh recreate langfuse-minio` | healthy; a new trace with a large payload lands |
| 10 | langfuse-postgres `POSTGRES_PASSWORD_FILE` | `env $O scripts/stack.sh recreate langfuse-postgres` | healthy; logs show no initdb (`podman logs synapse-langfuse-postgres-1 2>&1 \| grep -c initdb` is 0); old traces still listed |
| 11 | langfuse-worker, then langfuse-web (wrapper) | `env $O scripts/stack.sh recreate langfuse-worker`, then `... recreate langfuse-web` | admin login; an old trace opens (SALT and ENCRYPTION_KEY unchanged); worker healthy |
| 12 | Remove the secret lines from `.env` | see below | `secrets-check` shows `none` for each file; `check_inspect_clean.sh` prints `inspect clean: PASS` |

Step 12 keeps a backup in `.secrets/`. It removes only the moved names. The ids stay.

```sh
(umask 077; cp .env .secrets/env.backup-$(date +%Y%m%d))
grep -vE '^(LIVEKIT_API_SECRET|LANGFUSE_(SECRET_KEY|NEXTAUTH_SECRET|SALT|ENCRYPTION_KEY|POSTGRES_PASSWORD|CLICKHOUSE_PASSWORD|REDIS_AUTH|MINIO_PASSWORD|ADMIN_PASSWORD|VIEWER_PASSWORD)|TEST_RESET_TOKEN)=' .env > .env.new
chmod 600 .env.new && mv .env.new .env
scripts/stack.sh secrets-check && scripts/check_inspect_clean.sh
```

Rollback for step 12: `cp .secrets/env.backup-<date> .env`.

## Rotate after the move

Moving is not rotating. Every value below was readable through `podman inspect` before the move, so it stays exposed until rotated. Rotate only after step 12.

| When | Secret | How |
|---|---|---|
| Any time (roll-safe) | LiveKit secret (and key id) | `scripts/synapse rotate livekit --yes` (`livekit-key-id` for the id) |
| Any time | `LANGFUSE_NEXTAUTH_SECRET` | `scripts/synapse rotate nextauth --yes`; Langfuse logins sign in again |
| Any time | `LANGFUSE_REDIS_AUTH` | `scripts/synapse rotate redis-auth --yes`; it recreates redis, web and worker |
| Any time | `TEST_RESET_TOKEN` | `scripts/synapse rotate test-reset-token --yes` |
| Sibling project window | Langfuse project key pair | the procedure below |
| Sibling project window | `LANGFUSE_ADMIN_PASSWORD` | change it in the Langfuse UI, then write the new value to `.secrets/langfuse/admin_password` |
| Sibling project window | postgres and ClickHouse passwords | the store procedure below |
| Never | `LANGFUSE_SALT`, `LANGFUSE_ENCRYPTION_KEY` | data-tied: a new value makes stored data unreadable. Accepted |

`setup rotate` refuses the data-tied rows on purpose. Their rotation is the manual in-store procedure below.

### The Langfuse project key pair

Agreed with sibling project: synapse owns this key pair and its rotation window. Nothing rotates without an agreed window, and both sides confirm each step.

1. Agree a window with sibling project.
2. Create the NEW key pair in the Langfuse UI (project synapse).
3. Tell sibling project. They reseal their two sealed rows (`langfuse-public-key`, `langfuse-secret-key`) with their secret CLI and restart their watcher. Their copy is in a sealed DB, not a file.
4. Write the new secret key to `.secrets/langfuse/secret_key` and the public key to the `LANGFUSE_PUBLIC_KEY` line of `.env`. Then `env $O scripts/stack.sh recreate callstate memory agent`.
5. Verify new traces land from both synapse and the watcher.
6. Revoke the OLD key pair in the Langfuse UI.

### Store passwords (shared Langfuse database)

The Langfuse stores are shared with sibling project. Never reset or recreate their volumes. Change the role inside the store first, then the file, then the clients.

1. Agree a window with sibling project.
2. Postgres: `ALTER ROLE postgres PASSWORD '<new>'` inside `synapse-langfuse-postgres-1`. Send the statement on stdin, never as an argument.
3. Write the new value to `.secrets/langfuse/postgres_password` (mode 600, `printf '%s'`).
4. Recreate `langfuse-worker`, then `langfuse-web`. Verify login and an old trace.
5. ClickHouse: its entrypoint rewrites `users.d` from the file at each start (inferred from the compose comment, not tested). Write the file, recreate `langfuse-clickhouse`, then the worker and web.
6. MinIO root: needs owner review first.

## Not covered by inspect, accepted

- **Wrappers.** The Langfuse wrapper (`deploy/secret-env.sh`) and the MinIO start export the value into that process's environment. So `/proc/<pid>/environ` and `podman exec <c> env` show it, from inside the container or the socket. The same holds for the agent's LiveKit SDK copy and the Langfuse migration's `prisma --url`.
- **The podman socket.** sibling project's `synapse-watcher-podman-proxy-1` mounts the rootless podman socket read-write. Whoever reaches the socket can `podman exec` into any container. Ask sibling project which calls its proxy forwards.
- **The host files.** `.secrets/` holds every credential in the clear. A backup must leave it out or encrypt it.
