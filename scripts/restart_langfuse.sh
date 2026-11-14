#!/bin/sh
# Run by `pki.py watch --on-renew` (STACK_MTLS=1) after certificates are renewed. Langfuse's Redis and Postgres servers and its web and
# worker clients read their certificates once at start, so they restart onto the new files (24 h leaves). The stores first, then web,
# its TLS sidecar (shares web's network namespace) and the worker.
set -u
for c in langfuse-redis langfuse-postgres langfuse-clickhouse langfuse-minio langfuse-web langfuse-tls langfuse-worker; do
  podman restart "synapse-$c-1" || echo "restart of $c failed" >&2
done
