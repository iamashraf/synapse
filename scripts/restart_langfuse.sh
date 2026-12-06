#!/bin/sh
# Run by `pki.py watch --on-renew` (STACK_MTLS=1) after certificates are renewed. Langfuse's Redis and Postgres servers and its web and
# worker clients read their certificates once at start, so they restart onto the new files (24 h leaves). The stores first, then web,
# its TLS sidecar (shares web's network namespace) and the worker.
set -u
for c in langfuse-redis langfuse-postgres langfuse-clickhouse langfuse-minio langfuse-web langfuse-tls langfuse-worker; do
  podman restart "synapse-$c-1" || echo "restart of $c failed" >&2
done
# call-state's Postgres (profile callstate-pg, often not running): SIGHUP re-reads the certificate files with no restart and no dropped connection
if podman container exists synapse-callstate-postgres-1; then
  podman kill --signal HUP synapse-callstate-postgres-1 >/dev/null || echo "reload of callstate-postgres failed" >&2
fi
