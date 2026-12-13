# Secrets rollout: from env values to files

This runbook moves the live stack's credentials from environment values to files under `/run/secrets`. Each step recreates one service with the same values. Nothing rotates and no volume changes.

## Rules for every step

- Recreate only the named service. Never `down`, `rm`, `prune` or `reset`, and never touch a `synapse_langfuse_*` volume.
- Use the overlays the stack runs with. Today: `O="STACK_DEMO=1 STACK_MTLS=1 STUDIO_USE_ANT_LOGIN=1"`.
- Recreate with `env $O scripts/stack.sh recreate <service>`. It runs `compose up -d --no-deps --force-recreate` on that service only.
- `scripts/stack.sh precheck <service>...` runs the same refusals and changes nothing. `synapse rotate` runs it before writing a new value. If `podman ps -a` gives no list, both refuse a netns parent (fail closed).
- `recreate` warns about any orphan `<hash>_synapse-<service>-N` container and never removes one. Ask the owner.
- Verify each step three ways: the service is healthy (`scripts/stack.sh status`), its feature works, and `scripts/check_inspect_clean.sh` prints `PASS <container>` (names and PASS/FAIL only).
- No `scripts/stack.sh up` or `down` until step 13: `up` recreates services on the new wiring all at once. The certificate renewer only runs `podman restart`, which keeps each container's old wiring.
- Steps 8 to 12 recreate shared Langfuse services and pause sibling project's traces. Get the owner's GO and warn sibling project first.

### Services with a network sidecar

`livekit-tls` and `langfuse-tls` share the parent's network namespace (`network_mode: service:`). Podman will not remove a parent while its sidecar exists, so a plain recreate stops the parent and then fails. In a live deploy this caused a 65 s LiveKit outage and an orphan `<hash>_synapse-livekit-1`. A sidecar alone recreates fine.

- `recreate langfuse-web`, and `recreate livekit` without `STACK_MTLS=1`, exit 2 and change nothing.
- With `STACK_MTLS=1`, `recreate livekit` removes `synapse-livekit-tls-1`, recreates `livekit`, then creates the sidecar again. LiveKit signalling is down for those seconds, so no call can start. If a step fails, the message says what is left.
- `console-tls` is the same for `console`, but holds no state, so `stack.sh` handles it. With `STACK_MTLS=1 STACK_CONSOLE_TLS=1`, `recreate console` removes `synapse-console-tls-1`, recreates `console`, then creates the sidecar. `synapse rotate` uses the same command.
  - This is the one `podman rm -f` that `stack.sh` runs without `STACK_CONFIRM_DESTROY=1`. It names only `synapse-console-tls-1`.
  - `recreate` does not wait for the sidecar. Check `stack.sh status` and https://console.localhost:8943/api/health.
  - Without the flag, `console` is refused while the sidecar exists. Re-run with the flag.
  - If a step fails, https://console.localhost:8943 is down until the re-run the message names succeeds.
  - `down` removes the sidecar with or without the flag.
  - To add it to a running stack, use `recreate console`, not `up`: `up` creates the sidecar without recreating `console`, so it never turns healthy.

## Rollback for any step

The old compose still works until step 13, because `.env` keeps its lines. Restore the compose files from the commit before the secrets change landed:

```sh
PRE=<commit before the secrets change>
git restore --source "$PRE" --worktree -- deploy/compose.yaml deploy/compose.mtls.yaml   # the old files, nothing staged
env $O scripts/stack.sh recreate <service>
git restore --source HEAD --worktree -- deploy/compose.yaml deploy/compose.mtls.yaml     # back to the new wiring; the recreated service stays on the old one
```

The new image reads a plain value with a warning, so a rolled-back app service starts. The image's source id does not cover the compose files, so `recreate` does not call it stale. Do not roll back past step 13.

## Steps

| # | What | Command | Feature check |
|---|---|---|---|
| 1 | Copy each `.env` value into its file (no container changes) | `scripts/stack.sh ensure-secrets`, then `scripts/stack.sh secrets-check` | exit 0: no MISSING, no DIFFERS, every folder 700; `livekit/keys` has no `.env` line |
| 2 | New image; console and knowledge get the start-up check | `scripts/build_images.sh app`, then `env $O scripts/stack.sh recreate console knowledge` | console login, an answers page |
| 3 | studio (only when the `studio-assistant` profile runs) | `env $O scripts/stack.sh recreate studio` | its health check; a console studio page loads |
| 4 | callstate: livekit secret, tracing key | `env $O scripts/stack.sh recreate callstate` | a call starts; a trace lands in Langfuse |
| 5 | memory: tracing key | `env $O scripts/stack.sh recreate memory` | a recall in a call; a memory span in Langfuse |
| 6 | agent (both replicas) | `env $O scripts/stack.sh recreate agent` | an e2e call connects and speaks |
| 7 | livekit `--key-file`: BLOCKED, see the sidecar gate | `env $O scripts/stack.sh recreate livekit` refuses (exit 2, nothing stopped) | an e2e call connects |
| 8 | langfuse-redis: config file, not argv | `env $O scripts/stack.sh recreate langfuse-redis` | healthy; web and worker still healthy |
| 9 | langfuse-clickhouse `CLICKHOUSE_PASSWORD_FILE` | `env $O scripts/stack.sh recreate langfuse-clickhouse` | healthy (the probe runs an authenticated query) |
| 10 | langfuse-minio: password from its file | `env $O scripts/stack.sh recreate langfuse-minio` | healthy; a new trace with a large payload lands |
| 11 | langfuse-postgres `POSTGRES_PASSWORD_FILE` | `env $O scripts/stack.sh recreate langfuse-postgres` | healthy; `podman logs synapse-langfuse-postgres-1 2>&1 \| grep -c initdb` is 0; old traces still listed |
| 12 | langfuse-worker, then langfuse-web (wrapper), after both gates below. langfuse-web is BLOCKED like step 7 | `env $O scripts/stack.sh recreate langfuse-worker`. Then `... recreate langfuse-web`, which refuses (exit 2, nothing stopped) | admin login; an old trace opens (SALT and ENCRYPTION_KEY unchanged); worker healthy |
| 13 | Remove the secret lines from `.env`. Blocked until steps 7 and 12 are done, and every rotation below with it | see Step 13 | `secrets-check` shows `none` for each file; `check_inspect_clean.sh` prints `inspect clean: PASS` |

### Step 9 also sets the system log TTL

Step 9's recreate mounts `deploy/langfuse-clickhouse-system-log-ttl.xml`: ClickHouse's own `system.*_log` tables keep 7 days. A `podman restart` does not pick it up; only the recreate in the window agreed with sibling project does.

- Each changed table is renamed at its first log flush after the start (`system.query_log_0` and so on) and a new one is made. The old rows stay on the data volume until the owner drops the `_0` tables by hand. Never drop a Langfuse table.
- Check after the recreate. The flush makes every table now; it prints 12.

```sh
podman exec synapse-langfuse-clickhouse-1 sh -c 'CLICKHOUSE_PASSWORD="$(cat /run/secrets/langfuse_clickhouse_password)" clickhouse-client --config-file /etc/clickhouse-server/config.d/synapse-tls.xml --secure --host langfuse-clickhouse --port 9440 --query "SYSTEM FLUSH LOGS; SELECT count() FROM system.tables WHERE database = '"'"'system'"'"' AND create_table_query LIKE '"'"'%toIntervalDay(7)%'"'"'"'
```
- It does not shrink the `langfuse_clickhouse_logs` volume, which holds the server's text logs (`/var/log/clickhouse-server`), not the tables.

The test-reset token is mounted only in the test posture (`deploy/compose.test.yaml`, layered by `stack.sh up --test`). A plain `recreate callstate` runs the product posture.

### Gate before steps 7 and 12: the netns sidecar

Steps 7 and 12 (langfuse-web) stay blocked until a podman-accepted order is proven. Prove it on a throwaway two-container project under another compose project name, never on `synapse`. The candidate order: remove the sidecar first, then recreate the parent and sidecar in one `up`. Then run it on the live stack in an owner window, warning sibling project first for langfuse-web.

Before running either step:

- `env $O scripts/stack.sh recreate livekit` (or `langfuse-web`) still exits 2 and names the sidecar.
- `podman ps -a --format '{{.Names}}' | grep -E '^[0-9a-f]+_synapse-'` prints nothing. The owner handles any orphan first.

### Gate before step 12: the wrapper

The wrapper relies on each image's entrypoint building `DATABASE_URL` from the `DATABASE_*` parts and appending `DATABASE_ARGS` (the mTLS `sslaccept=strict`). Checked 2026-11-26 for the pinned digests. Re-check whenever a digest changes. Both commands must print the assembly line, the `DATABASE_ARGS` line and `exec "$@"`:

```sh
podman run --rm --pull=never --network=none --entrypoint cat docker.io/langfuse/langfuse@sha256:ab20d54ee3304ffc9f73965d9dde665eed64111ae32fca96b7449fc90d246bbe web/entrypoint.sh | grep -nE 'DATABASE_URL=|DATABASE_ARGS|exec "\$@"'
podman run --rm --pull=never --network=none --entrypoint cat docker.io/langfuse/langfuse-worker@sha256:35e1ff6578a7d43458bf45c92eb46fcefa753967008d58bd98c961a09b1b3f03 worker/entrypoint.sh | grep -nE 'DATABASE_URL=|DATABASE_ARGS|exec "\$@"'
```

### Step 13

Keep a backup in `.secrets/` and remove only the moved names. The ids stay.

```sh
(umask 077; cp .env .secrets/env.backup-$(date +%Y%m%d))
grep -vE '^(LIVEKIT_API_SECRET|LANGFUSE_(SECRET_KEY|NEXTAUTH_SECRET|SALT|ENCRYPTION_KEY|POSTGRES_PASSWORD|CLICKHOUSE_PASSWORD|REDIS_AUTH|MINIO_PASSWORD|ADMIN_PASSWORD|VIEWER_PASSWORD)|TEST_RESET_TOKEN)=' .env > .env.new
chmod 600 .env.new && mv .env.new .env
scripts/stack.sh secrets-check && scripts/check_inspect_clean.sh
```

Rollback: `cp .secrets/env.backup-<date> .env`.

## Rotate after the move

Moving is not rotating. Every value below was readable through `podman inspect` before the move, so it stays exposed until rotated. Rotate only after step 13.

| When | Secret | How |
|---|---|---|
| Owner window (blocked under mTLS) | LiveKit secret (and key id) | `scripts/synapse rotate livekit --yes` (`livekit-key-id` for the id). Under mTLS it refuses before writing (exit 1) until the livekit order is proven live |
| Any time | `TEST_RESET_TOKEN` | `scripts/synapse rotate test-reset-token --yes` |
| Sibling project window | `LANGFUSE_NEXTAUTH_SECRET` | `scripts/synapse rotate nextauth --yes`. It recreates the shared langfuse-web; Langfuse logins sign in again. Under mTLS it refuses before writing until the langfuse-web order is proven live |
| Sibling project window | `LANGFUSE_REDIS_AUTH` | `scripts/synapse rotate redis-auth --yes`. It recreates the shared redis, web and worker. Same mTLS refusal |
| Sibling project window | Langfuse project key pair | the procedure below |
| Sibling project window | `LANGFUSE_ADMIN_PASSWORD` | change it in the Langfuse UI, then write the new value to `.secrets/langfuse/admin_password` |
| Sibling project window | postgres and ClickHouse passwords | the store procedure below |
| Never | `LANGFUSE_SALT`, `LANGFUSE_ENCRYPTION_KEY` | data-tied: a new value makes stored data unreadable. Accepted |

`setup rotate` refuses the data-tied rows on purpose.

### The Langfuse project key pair

Synapse owns this key pair and its rotation window (agreed with sibling project). Nothing rotates without an agreed window, and both sides confirm each step.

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
3. Write the new value to `.secrets/langfuse/postgres_password` (mode 600, `printf '%s'`). Use URL-safe characters only: the entrypoint splices it into `DATABASE_URL` without encoding.
4. Recreate `langfuse-worker`, then `langfuse-web` (refused under mTLS, see the sidecar gate). Verify login and an old trace.
5. ClickHouse: its entrypoint rewrites `users.d` from the file at each start (inferred from the compose comment, not tested). Write the file, recreate `langfuse-clickhouse`, then the worker and web.
6. MinIO root: needs owner review first.

## Not covered by inspect, accepted

- **Wrappers.** The Langfuse wrapper (`deploy/secret-env.sh`) and the MinIO start export the value into the process environment, so `/proc/<pid>/environ` and `podman exec <c> env` show it. The same holds for the agent's LiveKit SDK copy (the SDK writes `LIVEKIT_API_SECRET` into the worker's environment).
- **Process arguments.** Langfuse web's start runs `prisma db execute --url "$DIRECT_URL"`, which carries the database password. While it runs, `podman top <container> args` shows it.
- **The podman socket.** sibling project's `synapse-watcher-podman-proxy-1` mounts the rootless podman socket read-write. Whoever reaches it can `podman exec` into any container. Ask sibling project which calls its proxy forwards.
- **The host files.** `.secrets/` holds every credential in the clear. A backup must leave it out or encrypt it.
