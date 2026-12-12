#!/bin/sh
# Wipe the old demo customer data in Synapse's own stores, after a backup. The customer ref store starts clean; nothing is migrated.
# Usage: DEMO_WIPE_CONFIRM=1 [APP_IMAGE=...] [STATE_VOLUME=...] [BACKUP_DIR=...] scripts/demo_wipe.sh
# Wipes: call-state's state.db (bank, calls, cards, refs, consent; volume synapse_callstate_state) and the memory service's
# memory.db (memory, episodes, facts, tombstones) plus its mem0 folder (results/stack/memory). Never Langfuse, never another
# project's volumes, never the audit logs or chain (they are evidence; rows written from now on name refs, older rows keep ids).
# call-state and memory must be stopped first: the script refuses while either runs and never stops anything itself.
# STORE_BACKEND=postgres (scripts/demo_store.sh): callstate-postgres stays up. The backup is a pg_dump and the wipe drops every
# table of call-state's database in one transaction. A state.db left from before the cutover is not touched, and dropped rows
# can stay in the database's WAL until it is overwritten.
# After it: start the stack (call-state seeds C1001/C1002 with fresh refs and new random credentials in .secrets/demo/bank-seed/bank.env), then DEMO_RESEED_CONFIRM=1 scripts/demo_reseed.sh all
# (fresh C2001..C2006, new refs, new seed file, C2001 voice re-enrolled), and add more with `python -m synapse.callstate add-customer`.
set -eu
[ "${DEMO_WIPE_CONFIRM:-}" = 1 ] || { echo "set DEMO_WIPE_CONFIRM=1 to back up and wipe the demo customer data" >&2; exit 2; }
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
P="${COMPOSE_PROJECT:-synapse}"
IMG="${APP_IMAGE:-localhost/synapse-app:latest}"
VOL="${STATE_VOLUME:-${P}_callstate_state}"
MEM="$ROOT/results/stack/memory"
TS="$(date +%Y%m%d-%H%M%S)"
BK="${BACKUP_DIR:-$ROOT/results/demo-out}/wipe-$TS"
umask 077

# refuse while a writer is up: a file deleted under a running SQLite service is not wiped, and its WAL can write it back
names="$(command podman ps --format '{{.Names}}')" || { echo "podman ps failed: cannot tell whether call-state or memory runs, so nothing was changed" >&2; exit 1; }
if printf '%s\n' "$names" | grep -Eq '^synapse-(callstate|memory)-[0-9]+$'; then
  echo "call-state or memory is running: stop them first (nothing was changed)" >&2; exit 1
fi
. "$ROOT/scripts/demo_store.sh"
store_check "$names"
[ "$(cd "$MEM" 2>/dev/null && pwd -P || true)" = "$(cd "$ROOT/results/stack" 2>/dev/null && pwd -P || echo none)/memory" ] \
  || { echo "results/stack/memory is missing or resolves outside the repo: nothing was changed" >&2; exit 1; }
run() { n="$1"; shift; command podman run --rm --name "synapse-wipe-$n-$TS" --network none --read-only --tmpfs /tmp --user app "$@"; }

echo "1/3 backup to $BK"
mkdir -p "$BK"
if [ "$STORE" = postgres ]; then
  sh "$ROOT/scripts/callstate_pg.sh" dump "$BK"
else
  run backup -v "$VOL":/state:ro -v "$BK":/backup "$IMG" python -c \
    "import os,sqlite3;p='/state/state.db'
if os.path.exists(p):
    s=sqlite3.connect('file:'+p+'?mode=ro',uri=True);d=sqlite3.connect('/backup/state.db');s.backup(d);d.close();print('state.db backed up')
else: print('no state.db')"
fi
for f in memory.db memory.db-wal memory.db-shm; do [ ! -f "$MEM/$f" ] || cp -p "$MEM/$f" "$BK/$f"; done
[ ! -d "$MEM/mem0" ] || cp -Rp "$MEM/mem0" "$BK/mem0"
chmod -R go-rwx "$BK"

echo "2/3 wipe"
if [ "$STORE" = postgres ]; then
  pg_run "synapse-wipe-wipe-$TS" -e SYNAPSE_DEMO_SEED=1 "$IMG" python -m synapse.callstate wipe-store
else
  run wipe -v "$VOL":/state "$IMG" sh -c 'rm -f /state/state.db /state/state.db-wal /state/state.db-shm'
fi
rm -f "$MEM/memory.db" "$MEM/memory.db-wal" "$MEM/memory.db-shm"
rm -rf "$MEM/mem0"

next="start the stack, then DEMO_RESEED_CONFIRM=1"
[ "$STORE" = sqlite ] || next="start memory and call-state with its Postgres overlay (never stack.sh up: it starts SQLite), then STORE_BACKEND=postgres DEMO_RESEED_CONFIRM=1"
echo "3/3 done: backup in $BK. Next: $next scripts/demo_reseed.sh all"
