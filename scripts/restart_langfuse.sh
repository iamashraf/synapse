#!/bin/sh
# Run by `pki.py watch --on-renew` (STACK_MTLS=1) after certificates are renewed. Langfuse may be shared with other projects, so each step is
# written to a notice file they can watch (default results/stack/langfuse-restarts.log, one line per step) and the order is kept:
# Postgres reloads its certificate on SIGHUP (no restart, no dropped connection); Redis, ClickHouse and MinIO read theirs once at
# start, so they restart, each one waited on until its health check passes (bounded). Only then do web, its TLS sidecar (shares web's
# network namespace) and the worker restart. If a store is not healthy in time, web, the sidecar and the worker are left running and
# the script exits 1.
# LANGFUSE_HEALTH_WAIT seconds per container (default 120), LANGFUSE_RESTART_NOTICE the notice file.
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd -P)"
P="${COMPOSE_PROJECT:-synapse}"
WAIT="${LANGFUSE_HEALTH_WAIT:-120}"
NOTICE="${LANGFUSE_RESTART_NOTICE:-$ROOT/results/stack/langfuse-restarts.log}"
mkdir -p "$(dirname "$NOTICE")"
note() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >> "$NOTICE"; echo "$*"; }

# healthy: the health check says so, or the container has none and is running
wait_healthy() {
  n=0
  while [ "$n" -lt "$WAIT" ]; do
    s="$(podman inspect --format '{{.State.Health.Status}}|{{.State.Running}}' "$1" 2>/dev/null || true)"
    case "$s" in healthy\|* | \|true | none\|true) return 0 ;; esac
    sleep 1
    n=$((n + 1))
  done
  return 1
}

restart() {
  if podman restart "$P-$1-1" >/dev/null && wait_healthy "$P-$1-1"; then note "restarted $1 onto new certificates, healthy"; return 0; fi
  note "restart of $1 failed or it is not healthy after ${WAIT}s"
  return 1
}

rc=0
note "certificate renewal: Langfuse certificate reload starting"
for c in langfuse-redis langfuse-clickhouse langfuse-minio; do restart "$c" || rc=1; done
if podman kill --signal HUP "$P-langfuse-postgres-1" >/dev/null; then note "reloaded langfuse-postgres (SIGHUP)"; else note "reload of langfuse-postgres failed"; rc=1; fi
if [ "$rc" != 0 ]; then
  note "a store is not ready: langfuse-web, langfuse-tls and langfuse-worker were not restarted"
  exit 1
fi
for c in langfuse-web langfuse-tls langfuse-worker; do restart "$c" || rc=1; done
# call-state's Postgres (profile callstate-pg, often not running): SIGHUP re-reads the certificate files with no restart and no dropped connection
if podman container exists "$P-callstate-postgres-1"; then
  podman kill --signal HUP "$P-callstate-postgres-1" >/dev/null || echo "reload of callstate-postgres failed" >&2
fi
if [ "$rc" = 0 ]; then note "Langfuse certificate reload done"; else note "Langfuse certificate reload finished with failures"; fi
exit "$rc"
