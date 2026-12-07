#!/bin/sh
# scripts/remask_stored.py for a stack whose store is Postgres: in a throwaway container beside callstate-postgres.
# Usage: scripts/remask_pg.sh            dry run: counts only
#        scripts/remask_pg.sh --apply    pg_dump and memory backup first (they hold the CLEAR text), then rewrite
# call-state and memory must be stopped, callstate-postgres up. env: APP_IMAGE, BACKUP_DIR, and scripts/demo_store.sh's.
set -eu
case "${1:-}" in "" | --apply) ;; *) echo "usage: scripts/remask_pg.sh [--apply]" >&2; exit 2 ;; esac
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
IMG="${APP_IMAGE:-localhost/synapse-app:latest}"
MEM="$ROOT/results/stack/memory"
TS="$(date +%Y%m%d-%H%M%S)"
umask 077
names="$(command podman ps --format '{{.Names}}')" || { echo "podman ps failed: nothing was changed" >&2; exit 1; }
if printf '%s\n' "$names" | grep -Eq '^synapse-(callstate|memory)-[0-9]+$'; then
  echo "call-state or memory is running: stop them first (nothing was changed)" >&2; exit 1
fi
. "$ROOT/scripts/demo_store.sh"
[ "$STORE" = postgres ] || { echo "the store is $STORE: run scripts/remask_stored.py itself (nothing was changed)" >&2; exit 1; }
store_check "$names"
mode="${1:-}"
set -- -v "$ROOT/scripts/remask_stored.py":/app/scripts/remask_stored.py:ro
memarg=""
if [ -f "$MEM/memory.db" ]; then set -- "$@" -v "$MEM":/data; memarg="--memory-db /data/memory.db"; fi
applyarg=""
if [ "$mode" = --apply ]; then
  BK="${BACKUP_DIR:-$ROOT/results/demo-out}/remask-$TS"
  mkdir -p "$BK"
  sh "$ROOT/scripts/callstate_pg.sh" dump "$BK"
  set -- "$@" -v "$BK":/backup
  applyarg="--apply --backup-dir /backup/memory"
fi
# shellcheck disable=SC2086 # memarg and applyarg are fixed words
pg_run "synapse-remask-$TS" "$@" "$IMG" python /app/scripts/remask_stored.py --state-db postgres $memarg $applyarg
